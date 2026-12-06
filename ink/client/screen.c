/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "fbink.h"

static const FBInkConfig base = {.no_viewport = true, .is_quiet = true};

int gallery_screen_open(const char *font) {
    int fd = fbink_open();
    if (fd < 0) return fd;
    int rc = fbink_init(fd, &base);
    if (rc >= 0) rc = fbink_add_ot_font(font, FNT_REGULAR);
    if (rc < 0) {
        fbink_close(fd);
        return rc;
    }
    return fd;
}

void gallery_screen_close(int fd) {
    fbink_free_ot_fonts();
    fbink_close(fd);
}

int gallery_screen_reinit(int fd) {
    return fbink_reinit(fd, &base);
}

int gallery_screen_draw(int fd, const unsigned char *pixels, int width, int top, int height,
                        bool dither, bool flash) {
    FBInkConfig cfg = base;
    cfg.ignore_alpha = true;
    cfg.sw_dithering = dither;
    cfg.no_refresh = !flash;
    cfg.is_flashing = flash;
    cfg.wfm_mode = WFM_GC16;
    int rc = fbink_print_raw_data(fd, pixels, width, height, (size_t) width * (size_t) height,
                                 0, (short) top, &cfg);
    if (rc >= 0 && flash) return fbink_wait_for_complete(fd, 0);
    return rc;
}

int gallery_screen_text(int fd, const char *text, short size, short top, short bottom,
                        short left, short right, bool centered, bool inverted) {
    FBInkOTConfig ot = {
        .margins = {.top = top, .bottom = bottom, .left = left, .right = right},
        .size_px = (unsigned short) size,
        .is_centered = centered,
    };
    FBInkConfig cfg = base;
    cfg.is_bgless = true;
    cfg.is_centered = centered;
    cfg.is_inverted = inverted;
    cfg.no_refresh = true;
    return fbink_print_ot(fd, text, &ot, &cfg, NULL);
}

int gallery_screen_refresh(int fd, unsigned width, unsigned top, unsigned height, bool flash) {
    FBInkConfig cfg = base;
    cfg.wfm_mode = WFM_GC16;
    cfg.is_flashing = flash;
    int rc = fbink_refresh(fd, top, 0, width, height, &cfg);
    if (rc >= 0) return fbink_wait_for_complete(fd, 0);
    return rc;
}
