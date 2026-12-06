#!/bin/sh
# Read-only probe for Kindle Voyage/WinterBreak2 Scriptlet.
# No API key or gallery contents are collected.
OUT=/mnt/us/galleryclear-ink-probe.txt
umask 077
{
    echo '=== GalleryClear Ink device probe ==='
    date
    id
    uname -a
    cat /proc/cpuinfo /proc/meminfo
    echo '=== Framebuffer ==='
    for f in /sys/class/graphics/fb0/virtual_size /sys/class/graphics/fb0/bits_per_pixel /sys/class/graphics/fb0/stride /sys/class/graphics/fb0/rotate; do
        [ ! -r "$f" ] || { printf '%s: ' "$f"; cat "$f"; }
    done
    echo '=== Input devices ==='
    cat /proc/bus/input/devices
    ls -l /dev/input /dev/fb0
    for f in /sys/class/input/event*/device/capabilities/key /sys/class/input/event*/device/capabilities/abs; do
        [ ! -r "$f" ] || { printf '%s: ' "$f"; cat "$f"; }
    done
    echo '=== Tools and ABI ==='
    for cmd in lipc-get-prop lipc-set-prop lipc-wait-event lipc-probe fbink readelf file getevent evtest; do
        command -v "$cmd" || true
    done
    if command -v readelf >/dev/null 2>&1; then readelf -h -A /bin/busybox; fi
    ls -l /lib/ld* /lib/libc.so* /usr/lib/liblipc* 2>/dev/null
    echo '=== PagePress properties ==='
    if command -v lipc-get-prop >/dev/null 2>&1; then
        for p in fsrkeypadEnable fsrkeypadPrevEnable fsrkeypadNextEnable; do
            printf '%s: ' "$p"
            lipc-get-prop -i com.lab126.deviced "$p"
        done
    fi
    echo '=== Power / screensaver interfaces ==='
    if command -v lipc-probe >/dev/null 2>&1; then
        lipc-probe com.lab126.powerd
        lipc-probe com.lab126.blanket
    fi
    echo '=== DONE ==='
} > "$OUT" 2>&1
