#ifndef INK_POLICY_H
#define INK_POLICY_H
#include <stdbool.h>
#include <stdint.h>

typedef enum { INK_NONE, INK_DELETE, INK_FAVORITE } InkMark;
typedef enum { INK_PREVIOUS, INK_REDRAW, INK_NEXT } InkNav;
typedef enum { INK_IGNORED, INK_KEY_PREVIOUS, INK_KEY_NEXT } InkKey;
typedef struct {
    InkMark mark;
    bool locked, zoomed, busy;
    bool key_down[2], has_press;
    uint64_t ticket, last_press_ms;
} InkState;
typedef struct {
    InkNav navigation;
    InkMark commit_mark;
    bool full_flash_before_image;
    uint64_t ticket;
} InkPlan;
typedef struct { bool status, controls, cover, zoomed; } InkFrame;

static inline bool ink_toggle_mark(InkState *s, InkMark m) {
    if (s->locked || s->busy || (m != INK_DELETE && m != INK_FAVORITE)) return false;
    s->mark = s->mark == m ? INK_NONE : m;
    return true;
}
static inline bool ink_toggle_zoom(InkState *s) {
    if (s->locked || s->busy) return false;
    s->zoomed = !s->zoomed;
    return true;
}
static inline InkFrame ink_frame(const InkState *s) {
    return (InkFrame){ !s->locked, !s->locked, s->locked, !s->locked && s->zoomed };
}
static inline void ink_set_locked(InkState *s, bool locked) { s->locked = locked; }
static inline bool ink_begin(InkState *s, InkNav nav, InkPlan *plan) {
    if (s->locked || s->busy || nav < INK_PREVIOUS || nav > INK_NEXT) return false;
    s->busy = true;
    *plan = (InkPlan){ nav, nav == INK_NEXT ? s->mark : INK_NONE, true, ++s->ticket };
    return true;
}
/* Call only after the target image is prepared. A locked display cannot be replaced.
 * A successful finish requires an already completed full-flash barrier and journal handling.
 * Failed preparation retains the original photo and mark. */
static inline bool ink_finish(InkState *s, uint64_t ticket, bool success, bool flash_complete) {
    if (s->locked || !s->busy || ticket != s->ticket || (success && !flash_complete)) return false;
    s->busy = false;
    if (success) { s->mark = INK_NONE; s->zoomed = false; }
    return true;
}
/* Use EV_KEY values 0=release, 1=press, 2=repeat. Timestamps must be monotonic. */
static inline InkKey ink_pagepress(InkState *s, unsigned code, int value, uint64_t ms) {
    int i = code == 104 ? 0 : code == 109 ? 1 : -1;
    if (i < 0) return INK_IGNORED;
    if (value == 0) { s->key_down[i] = false; return INK_IGNORED; }
    if (value != 1 || s->key_down[i]) return INK_IGNORED;
    s->key_down[i] = true;
    if (s->locked || s->busy) return INK_IGNORED;
    if (s->has_press && (ms < s->last_press_ms || ms - s->last_press_ms < 250)) return INK_IGNORED;
    s->has_press = true; s->last_press_ms = ms;
    return i == 0 ? INK_KEY_PREVIOUS : INK_KEY_NEXT;
}
#endif
