/*
 * The drive model of samestop-drive. See drive_model.h.
 */
#include "drive_model.h"

#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "../common/ss_msg.h"

static double absd(double x)
{
    return x < 0.0 ? -x : x;
}

/* Precedence STOPPED > HOLD > IDLE > DRIVE; stored in d->state. */
static int32_t derive(ss_drive_t *d)
{
    if (d->stop_latched) d->state = SS_DRIVE_STOPPED;
    else if (d->hold) d->state = SS_DRIVE_HOLD;
    else if (!d->safety_seen || !d->cmd_seen || d->cmd_age >= SS_IDLE_TICKS) d->state = SS_DRIVE_IDLE;
    else d->state = SS_DRIVE_DRIVE;
    return d->state;
}

void drive_init(ss_drive_t *d)
{
    memset(d, 0, sizeof *d);
    d->state = SS_DRIVE_IDLE;
    d->speed_m_s = 0.0;
    d->distance_m = 0.0;
}

int32_t drive_on_safety(ss_drive_t *d, uint16_t state, uint32_t seq)
{
    d->safety_seen = 1;
    d->safety_age = 0;
    d->last_seq = seq;
    if (state == SS_SAFETY_RUN) d->hold = 0;
    else d->stop_latched = 1; /* STOP, and any state this drive does not know: fail-safe */
    return derive(d);
}

int32_t drive_on_cmd(ss_drive_t *d, int32_t target_mm_s)
{
    d->cmd_seen = 1;
    d->cmd_age = 0;
    d->target_mm_s = target_mm_s;
    return derive(d);
}

int32_t drive_on_disconnect(ss_drive_t *d)
{
    d->hold = 1;
    return derive(d);
}

int32_t drive_step(ss_drive_t *d)
{
    if (d->safety_age < UINT32_MAX) d->safety_age++;
    if (d->cmd_age < UINT32_MAX) d->cmd_age++;
    if (d->safety_seen && d->safety_age >= SS_DEADMAN_TICKS) d->hold = 1;
    int32_t state = derive(d);

    const double dt = SS_TICK_NS / 1e9;
    double t = state == SS_DRIVE_DRIVE ? d->target_mm_s / 1000.0 : 0.0;
    double v = d->speed_m_s;
    int same_sign = (t > 0.0 && v > 0.0) || (t < 0.0 && v < 0.0);
    double step = (absd(t) > absd(v) && (v == 0.0 || same_sign)) ? SS_ACCEL_M_S2 * dt : SS_BRAKE_M_S2 * dt;
    if (absd(t - v) <= step) v = t;
    else v = t > v ? v + step : v - step;
    if (absd(v) < SS_SPEED_EPS) v = 0.0;
    d->speed_m_s = v;
    d->distance_m += v * dt;
    return state;
}

static uint64_t bits_of(double x)
{
    uint64_t b;
    memcpy(&b, &x, sizeof b);
    return b;
}

static double double_of(uint64_t b)
{
    double x;
    memcpy(&x, &b, sizeof x);
    return x;
}

void drive_pub_init(ss_drive_pub_t *p)
{
    atomic_init(&p->seq, 0);
    atomic_init(&p->state, SS_DRIVE_IDLE);
    atomic_init(&p->speed_bits, bits_of(0.0));
    atomic_init(&p->distance_bits, bits_of(0.0));
}

void drive_pub_write(ss_drive_pub_t *p, const ss_drive_t *d)
{
    uint32_t s = atomic_load_explicit(&p->seq, memory_order_relaxed);
    atomic_store_explicit(&p->seq, s + 1, memory_order_relaxed);
    atomic_thread_fence(memory_order_release);
    atomic_store_explicit(&p->state, d->state, memory_order_relaxed);
    atomic_store_explicit(&p->speed_bits, bits_of(d->speed_m_s), memory_order_relaxed);
    atomic_store_explicit(&p->distance_bits, bits_of(d->distance_m), memory_order_relaxed);
    atomic_store_explicit(&p->seq, s + 2, memory_order_release);
}

int drive_pub_read(ss_drive_pub_t *p, ss_drive_snap_t *out)
{
    for (int i = 0; i < SS_PUB_TRIES; i++) {
        uint32_t s1 = atomic_load_explicit(&p->seq, memory_order_acquire);
        if (s1 & 1u) continue; /* a write is in progress */
        int32_t state = atomic_load_explicit(&p->state, memory_order_relaxed);
        uint64_t speed = atomic_load_explicit(&p->speed_bits, memory_order_relaxed);
        uint64_t distance = atomic_load_explicit(&p->distance_bits, memory_order_relaxed);
        atomic_thread_fence(memory_order_acquire);
        if (atomic_load_explicit(&p->seq, memory_order_relaxed) != s1) continue; /* torn */
        out->state = state;
        out->speed_m_s = double_of(speed);
        out->distance_m = double_of(distance);
        return 0;
    }
    return -1;
}

int drive_state_line(char *buf, size_t n, int32_t from, int32_t to, const char *cause, uint32_t seq, uint32_t gen)
{
    if (from == to) return 0;
    int len;
    if (to == SS_DRIVE_HOLD)
        len = snprintf(buf, n, "STATE from=%s to=HOLD cause=%s", ss_drive_state_name(from), cause);
    else if (from == SS_DRIVE_HOLD)
        len = snprintf(buf, n, "STATE from=HOLD to=%s cause=%s gen=%u", ss_drive_state_name(to), cause, gen);
    else
        len = snprintf(buf, n, "STATE from=%s to=%s seq=%u cause=%s", ss_drive_state_name(from),
                       ss_drive_state_name(to), seq, cause);
    if (len <= 0 || (size_t)len >= n) return -1;
    return len;
}
