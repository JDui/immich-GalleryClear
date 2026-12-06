#include "../core/policy.h"

bool gallery_toggle_mark(InkState *state, InkMark mark) {
    return ink_toggle_mark(state, mark);
}

bool gallery_toggle_zoom(InkState *state) {
    return ink_toggle_zoom(state);
}

bool gallery_begin(InkState *state, InkNav nav, InkPlan *plan) {
    return ink_begin(state, nav, plan);
}

bool gallery_finish(InkState *state, uint64_t ticket, bool success, bool flashed) {
    return ink_finish(state, ticket, success, flashed);
}

InkKey gallery_pagepress(InkState *state, unsigned code, int value, uint64_t milliseconds) {
    return ink_pagepress(state, code, value, milliseconds);
}
