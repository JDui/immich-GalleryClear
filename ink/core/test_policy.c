#include "policy.h"
#include <assert.h>
#include <stdio.h>
int main(void) {
    InkState s = {0}; InkPlan p; InkFrame f;
    assert(ink_toggle_mark(&s, INK_DELETE) && s.mark == INK_DELETE);
    assert(ink_toggle_mark(&s, INK_FAVORITE) && s.mark == INK_FAVORITE);
    assert(ink_toggle_mark(&s, INK_FAVORITE) && s.mark == INK_NONE);
    assert(ink_toggle_mark(&s, INK_DELETE));
    assert(ink_toggle_zoom(&s));
    ink_set_locked(&s, true); f = ink_frame(&s);
    assert(!f.status && !f.controls && f.cover && !f.zoomed);
    assert(!ink_begin(&s, INK_NEXT, &p));
    assert(!ink_toggle_mark(&s, INK_FAVORITE));
    assert(ink_pagepress(&s, 109, 1, 10) == INK_IGNORED);
    ink_set_locked(&s, false); f = ink_frame(&s);
    assert(f.status && f.controls && !f.cover && f.zoomed && s.mark == INK_DELETE);
    assert(ink_pagepress(&s, 109, 2, 20) == INK_IGNORED);
    assert(ink_pagepress(&s, 109, 0, 25) == INK_IGNORED);
    assert(ink_pagepress(&s, 109, 1, 30) == INK_KEY_NEXT);
    assert(ink_pagepress(&s, 109, 1, 35) == INK_IGNORED);
    assert(ink_begin(&s, INK_NEXT, &p) && p.commit_mark == INK_DELETE && p.full_flash_before_image);
    assert(!ink_begin(&s, INK_NEXT, &p));
    assert(!ink_finish(&s, p.ticket, true, false));
    ink_set_locked(&s, true);
    assert(!ink_finish(&s, p.ticket, true, true));
    ink_set_locked(&s, false);
    assert(ink_finish(&s, p.ticket, true, true) && s.mark == INK_NONE && !s.zoomed);
    assert(!ink_finish(&s, p.ticket, true, true));
    assert(ink_pagepress(&s, 109, 0, 50) == INK_IGNORED);
    assert(ink_pagepress(&s, 104, 1, 100) == INK_IGNORED);
    assert(ink_pagepress(&s, 104, 0, 110) == INK_IGNORED);
    assert(ink_pagepress(&s, 104, 1, 300) == INK_KEY_PREVIOUS);
    assert(ink_toggle_mark(&s, INK_FAVORITE));
    assert(ink_begin(&s, INK_REDRAW, &p) && p.commit_mark == INK_NONE);
    assert(ink_finish(&s, p.ticket, false, false) && s.mark == INK_FAVORITE);
    assert(ink_begin(&s, INK_NEXT, &p) && p.commit_mark == INK_FAVORITE);
    assert(ink_finish(&s, p.ticket, true, true));
    puts("Ink policy: all assertions passed");
    return 0;
}
