/*
 * The frame reader: follows the replay's frames in the QPP Signal Service for a
 * service that evaluates them (samestop-stoplogic; samestop-limiter).
 *
 * Frames: the replay writes Replay.SeqBegin=k first, then the changed signals,
 * Replay.Seq=k last. A frame is passed on only when Replay.Seq has moved past the
 * value this process last saw (the value present when it opened its inputs - the
 * snapshot - is never passed on), never for Seq 0, and only if Replay.SeqBegin
 * still equals Seq after the inputs were read.
 *
 * ss_fr_next returns
 *   SS_FR_FRAME  f holds the frame: its seq and one value per input (v[i] for inputs[i])
 *   SS_FR_SKIP   a new frame whose inputs could not be read (NOEVAL cause=read) or were
 *                mixed with the next frame's (INCONSISTENT)
 *   SS_FR_IDLE   no new frame within one poll timeout; on_tail(last_seen, "tail") was called
 *   SS_FR_TERM   ss_term_requested() (ss_util.h)
 * Diag lines (formats fixed, parsed with the stop logic's): WAIT, REOPEN, REWIND,
 * NOEVAL cause=read, INCONSISTENT. The hooks account for the frames it does not deliver.
 */
#ifndef SS_FRAME_H
#define SS_FRAME_H

#include <stdint.h>
#include <stdio.h>

#include "ss_qpp.h"

#define SS_FR_MAX_INPUTS 8
#define SS_FR_POLL_MS    100
typedef enum { SS_IN_U32, SS_IN_U16, SS_IN_U8, SS_IN_FLOAT, SS_IN_BOOL } ss_in_type_t;
typedef struct { const char *rel; ss_in_type_t type; } ss_input_t;              /* rel e.g. "Robot/Battery/Voltage" */
typedef union  { uint32_t u32; uint16_t u16; uint8_t u8; float f; int b; } ss_value_t;
typedef struct { uint32_t seq; ss_value_t v[SS_FR_MAX_INPUTS]; } ss_fr_frame_t;  /* v[i] belongs to inputs[i] */
typedef struct {
    void *ctx;
    void (*on_new_frame)(void *ctx, uint32_t seq);                /* new seq > last_seen, before any input is read */
    void (*on_tail)(void *ctx, uint32_t seen, const char *cause); /* frames up to seen will not be handled: "tail" | "reopen" */
} ss_fr_hooks_t;                                                  /* either pointer may be NULL */
typedef struct {
    const char *mnt; FILE *diag; uint32_t gen; const ss_input_t *inputs; int n_inputs; ss_fr_hooks_t hooks;
    ss_sig_t seq, seqbegin, peek, in[SS_FR_MAX_INPUTS];
    uint32_t last_seen; int rewound;
} ss_frame_reader_t;
enum { SS_FR_TERM = -1, SS_FR_IDLE = 0, SS_FR_FRAME = 1, SS_FR_SKIP = 2 };

/* No fd open, no hooks if h is NULL (*h is copied). in[0..n-1] are read in list order;
   0 <= n <= SS_FR_MAX_INPUTS, any other n aborts the process (message on stderr). */
void ss_fr_init(ss_frame_reader_t *r, const char *mnt, const ss_input_t *in, int n, FILE *diag, uint32_t gen, const ss_fr_hooks_t *h);
int  ss_fr_open(ss_frame_reader_t *r);   /* open + snapshot; 0, or -1 once ss_term_requested() */
int  ss_fr_next(ss_frame_reader_t *r, ss_fr_frame_t *f);
void ss_fr_finish(ss_frame_reader_t *r); /* on_tail(max(last_seen, peek), "tail") - call before END */
void ss_fr_close(ss_frame_reader_t *r);

#endif /* SS_FRAME_H */
