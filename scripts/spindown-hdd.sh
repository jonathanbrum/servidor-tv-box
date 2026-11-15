#!/bin/bash
# /lib/systemd/system-shutdown/spindown-hdd.sh
# Executado pelo systemd-shutdown no ultimo instante antes de congelar a CPU.
# Como o sistema agora roda no MicroSD WD 32 GB, e seguro desmontar/parar discos USB
# e desacoplar os controladores USB no desligamento.

case "$1" in
    poweroff|halt)
        /bin/sync
        for dev in /dev/sd?; do
            [ -b "$dev" ] || continue
            [ -x /usr/bin/sdparm ] && /usr/bin/sdparm --command=stop "$dev" >/dev/null 2>&1 || true
            [ -x /usr/sbin/hdparm ] && /usr/sbin/hdparm -y "$dev" >/dev/null 2>&1 || true
        done
        /bin/sleep 1

        for auth in /sys/bus/usb/devices/*/authorized; do
            [ -f "$auth" ] && echo 0 > "$auth" 2>/dev/null || true
        done

        for drv in ehci-platform ohci-platform; do
            drv_dir="/sys/bus/platform/drivers/$drv"
            [ -d "$drv_dir" ] || continue
            for dev in "$drv_dir"/*.usb; do
                [ -e "$dev" ] || continue
                basename "$dev" > "$drv_dir/unbind" 2>/dev/null || true
            done
        done

        if [ -e /sys/bus/platform/drivers/reg-fixed-voltage/usb1-vbus ]; then
            echo "usb1-vbus" > /sys/bus/platform/drivers/reg-fixed-voltage/unbind 2>/dev/null || true
        fi
        /bin/sleep 1
        ;;
esac
