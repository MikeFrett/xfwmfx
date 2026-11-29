#!/usr/bin/env python3
"""
Classic Window Effects (XfwmFX) - tray app for XFCE (X11)

Draws wireframe "zoom rectangles" when a window is opened, minimized,
restored, maximized or un-maximized.

While an effect plays, the real window can be made invisible and then revealed
the moment the rectangles land, so the effect and the window line up.

Needs (installed by install.sh):
    python3-gi  python3-gi-cairo  gir1.2-gtk-3.0  gir1.2-wnck-3.0
    gir1.2-ayatanaappindicator3-0.1   (optional, for the tray icon)

Needs the xfwm4 compositor ON (Settings Manager > Window Manager Tweaks > Compositor).

Run:   python3 XfwmFX_v3.py   (add --verbose to see which windows trigger effects)
Autostart on login:   python3 XfwmFX_v3.py --autostart
"""
import ctypes
import os
import signal
import sys
import time
from ctypes import POINTER, byref, c_char_p, c_int, c_long, c_ulong, c_void_p, cast

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Wnck", "3.0")
from gi.repository import Gdk, GLib, Gtk, Wnck  # noqa: E402
import cairo  # noqa: E402

try:  # the tray library prints a harmless "deprecated" warning; hide it
    GLib.log_set_handler("libayatana-appindicator", GLib.LogLevelFlags.LEVEL_WARNING,
                         lambda *a: None, None)
except Exception:
    pass

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
except (ValueError, ImportError):
    AppIndicator = None

try:  # newer name for unix_signal_add
    gi.require_version("GLibUnix", "2.0")
    from gi.repository import GLibUnix  # noqa: E402
    signal_add = GLibUnix.signal_add
except (ValueError, ImportError):
    signal_add = GLib.unix_signal_add

# ---------------------------------------------------------------- settings --
SPEEDS = {"Fast": 0.15, "Normal": 0.25, "Slow": 0.45}   # seconds per effect
DEFAULT_SPEED = "Normal"
TRAIL = 4            # how many rectangles follow each other (1 = single box)
TRAIL_GAP = 0.08     # spacing between trail rectangles
MAX_AT_ONCE = 4      # ignore extras (e.g. "Show Desktop" minimizing everything)
OPEN_START_SIZE = 32 # size of the little box a new window grows out of
MIN_WINDOW = (80, 50)  # don't animate windows smaller than this
IGNORE_CLASSES = ()  # e.g. ("caption", "notify") - skip windows whose class contains these
ICON = "window-new"  # tray icon (any icon name from your theme)
VERBOSE = "--verbose" in sys.argv
# ----------------------------------------------------------------------------


def close(a, b, tol=8):
    return all(abs(p - q) <= tol for p, q in zip(a, b))


class XProps:
    """A tiny direct line to the X server (libX11) for reading/writing window
    properties instantly, without starting any helper programs."""

    XA_CARDINAL = 6

    def __init__(self):
        L = ctypes.CDLL("libX11.so.6")
        L.XOpenDisplay.restype = c_void_p
        L.XOpenDisplay.argtypes = [c_char_p]
        L.XInternAtom.restype = c_ulong
        L.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
        L.XChangeProperty.restype = c_int
        L.XChangeProperty.argtypes = [c_void_p, c_ulong, c_ulong, c_ulong,
                                      c_int, c_int, c_void_p, c_int]
        L.XDeleteProperty.restype = c_int
        L.XDeleteProperty.argtypes = [c_void_p, c_ulong, c_ulong]
        L.XGetWindowProperty.restype = c_int
        L.XGetWindowProperty.argtypes = [c_void_p, c_ulong, c_ulong, c_long, c_long, c_int,
                                         c_ulong, POINTER(c_ulong), POINTER(c_int),
                                         POINTER(c_ulong), POINTER(c_ulong), POINTER(c_void_p)]
        L.XFree.restype = c_int
        L.XFree.argtypes = [c_void_p]
        L.XSync.restype = c_int
        L.XSync.argtypes = [c_void_p, c_int]
        L.XSetErrorHandler.restype = c_void_p
        L.XSetErrorHandler.argtypes = [c_void_p]
        self.L = L

        self.dpy = L.XOpenDisplay(None)
        if not self.dpy:
            raise RuntimeError("cannot open the X display")
        self.a_opacity = L.XInternAtom(self.dpy, b"_NET_WM_WINDOW_OPACITY", 0)
        self.a_icongeo = L.XInternAtom(self.dpy, b"_NET_WM_ICON_GEOMETRY", 0)

        # A window can vanish while we touch it; ignore the resulting X error on
        # *our* connection, and pass everyone else's errors on to the previous handler.
        errtype = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)
        self._old = None
        self._cb = errtype(self._on_error)
        old = L.XSetErrorHandler(cast(self._cb, c_void_p))
        self._old = errtype(old) if old else None

    def _on_error(self, dpy, event):
        if dpy == self.dpy or self._old is None:
            return 0
        return self._old(dpy, event)

    def _get_cardinals(self, w, atom, count):
        atype, fmt, n, after, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
        r = self.L.XGetWindowProperty(self.dpy, w, atom, 0, count, 0, self.XA_CARDINAL,
                                      byref(atype), byref(fmt), byref(n), byref(after), byref(data))
        out = None
        if r == 0 and data.value:
            if fmt.value == 32 and n.value >= count:
                arr = cast(data, POINTER(c_long))
                out = tuple(int(arr[i]) for i in range(count))
            self.L.XFree(data)
        return out

    def hide(self, xid, level=0):
        """Hide the client window; the WM propagates opacity to its frame.

        _NET_WM_WINDOW_OPACITY belongs on the client window.  EWMH requires
        the window manager to forward it to the enclosing frame, so writing
        the same property to the frame separately can cause split repainting.
        """
        value = (c_ulong * 1)(level)
        self.L.XChangeProperty(self.dpy, xid, self.a_opacity, self.XA_CARDINAL,
                               32, 0, value, 1)
        self.L.XSync(self.dpy, 0)
        return None

    def show(self, xid):
        self.L.XDeleteProperty(self.dpy, xid, self.a_opacity)
        self.L.XSync(self.dpy, 0)

    def is_invisible(self, xid):
        v = self._get_cardinals(xid, self.a_opacity, 1)
        return bool(v and v[0] <= 1)

    def icon_geometry(self, xid):
        """(x, y, w, h) of the window's panel button, if the panel published it."""
        out = self._get_cardinals(xid, self.a_icongeo, 4)
        return out if out and out[2] > 0 and out[3] > 0 else None


class Anim:
    """One wireframe animation, drawn in its own small click-through window."""

    def __init__(self, start, end, duration, on_done):
        self.start, self.end = start, end
        self.duration = duration
        self.on_done = on_done
        pad = 6
        x1 = min(start[0], end[0]) - pad
        y1 = min(start[1], end[1]) - pad
        x2 = max(start[0] + start[2], end[0] + end[2]) + pad
        y2 = max(start[1] + start[3], end[1] + end[3]) + pad
        self.ox, self.oy = x1, y1

        self.win = Gtk.Window(type=Gtk.WindowType.POPUP)   # no WM, no focus
        self.win.set_visual(self.win.get_screen().get_rgba_visual())
        self.win.set_app_paintable(True)
        self.win.set_decorated(False)
        self.win.set_accept_focus(False)
        self.win.set_default_size(x2 - x1, y2 - y1)
        self.win.move(x1, y1)
        self.win.connect("realize", self._on_realize)
        self.win.connect("draw", self._on_draw)

        self.t0 = time.monotonic()
        self.win.show_all()
        GLib.timeout_add(16, self._tick)

    def _on_realize(self, widget):
        # empty input region = mouse clicks pass straight through
        widget.get_window().input_shape_combine_region(cairo.Region(), 0, 0)

    def _on_draw(self, widget, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        span = (TRAIL - 1) * TRAIL_GAP
        head = min(1.0, (time.monotonic() - self.t0) / self.duration) * (1 + span)
        for i in reversed(range(TRAIL)):
            t = min(1.0, head - i * TRAIL_GAP)
            if t < 0:
                continue
            x, y, w, h = [s + (e - s) * t for s, e in zip(self.start, self.end)]
            cr.rectangle(x - self.ox + 0.5, y - self.oy + 0.5, w, h)
            cr.set_line_width(3)
            cr.set_source_rgba(0, 0, 0, 0.85)
            cr.stroke_preserve()
            cr.set_line_width(1)
            cr.set_source_rgba(1, 1, 1, 1)
            cr.stroke()
        return True

    def _tick(self):
        if time.monotonic() - self.t0 >= self.duration:
            self.win.destroy()
            self.on_done(self)
            return False
        self.win.queue_draw()
        return True


class Effects:
    def __init__(self):
        self.enabled = True
        self.open_fx = True        # effect for newly opened windows
        self.sync = True           # hide window during maximize / un-maximize effects
        self.sync_restore = True   # test the pre-hidden taskbar-restore path by default
        self.sync_open = True      # hide new windows during the open effect
        self.origin = "pointer"    # new windows grow from "pointer" or "center"
        self.duration = SPEEDS[DEFAULT_SPEED]

        try:
            self.x = XProps()
        except Exception as e:
            print("Note: direct X access unavailable (%s); windows won't be hidden "
                  "during effects and minimize will aim at the panel's center." % e)
            self.x = None

        self.active = []
        self.hidden = set()        # window ids currently made invisible by us
        self.parked = set()        # minimized windows kept transparent for their next restore
        self.holds = {}            # window id -> how many running effects need it hidden
        self.hist = {}             # window id -> recent geometries (minimize fallback)
        self.geometry_cache = {}   # window id -> {maximized: last settled geometry}
        self.geom_serial = {}      # invalidates delayed geometry-cache updates
        self.state = {}            # window id -> (minimized, maximized)
        self.pending = {}          # window id -> latest deferred transition token
        self.transition_serial = 0 # globally unique token; safe if an XID is reused
        self.ready = False

        self.screen = Wnck.Screen.get_default()
        self.screen.force_update()
        self.screen.connect("window-opened", self.on_opened)
        self.screen.connect("window-closed", self.on_closed)
        for w in self.screen.get_windows():
            self.on_opened(self.screen, w)
        self.ready = True          # windows that already exist get no open effect
        GLib.timeout_add(1500, self._watchdog)

    def log(self, what, win):
        if VERBOSE:
            print("%-9s name=%r class=%r" % (what, win.get_name(), win.get_class_group_name()))

    # ---- making the real window invisible/visible (xfwm4 compositor opacity) ----
    def set_hidden(self, win, hide):
        if not self.x:
            return
        xid = win.get_xid()
        if hide == (xid in self.hidden):
            return
        if VERBOSE:
            print("%-9s %r" % ("hide" if hide else "show", win.get_name()))
        if hide:
            self.hidden.add(xid)
            self.x.hide(xid)
            if VERBOSE:
                print("          opacity set on client window %s" % hex(xid))
        else:
            self.hidden.discard(xid)
            self.x.show(xid)

    def acquire(self, win):
        """An effect needs this window hidden (several effects can overlap)."""
        xid = win.get_xid()
        self.holds[xid] = self.holds.get(xid, 0) + 1
        self.set_hidden(win, True)

    def release(self, win):
        """An effect is done; the window reappears when the last one lets go."""
        xid = win.get_xid()
        n = self.holds.get(xid, 0) - 1
        if n > 0:
            self.holds[xid] = n
        elif xid in self.parked:
            # An overlapping effect finished, but this window is still
            # minimized.  Keep the opacity property parked until it is restored.
            self.holds.pop(xid, None)
        else:
            self.holds.pop(xid, None)
            self.set_hidden(win, False)

    def _pulse(self, win, level):
        """Re-send near-zero opacity to encourage a compositor repaint."""
        if self.x and win.get_xid() in self.hidden:
            self.x.hide(win.get_xid(), level)
        return False

    def unstick(self):
        """Make every window visible again (tray menu: 'Unhide all windows')."""
        if self.x:
            for xid in list(self.state):
                self.x.show(xid)
        self.hidden.clear()
        self.parked.clear()
        self.holds.clear()

    def restore_all(self):
        self.unstick()

    def _watchdog(self):
        """Safety net: a window that is invisible but not because of a running
        effect gets its visibility back."""
        if self.x:
            for xid in list(self.state):
                if xid not in self.hidden and self.x.is_invisible(xid):
                    if VERBOSE:
                        print("watchdog: un-hiding stuck window", hex(xid))
                    self.x.show(xid)
        return True

    # ---- window tracking ----
    def on_opened(self, screen, win):
        xid = win.get_xid()
        if xid in self.state:
            return
        initial_geometry = tuple(win.get_geometry())
        initial_state = (win.is_minimized(), win.is_maximized())
        self.hist[xid] = [initial_geometry]
        self.geometry_cache[xid] = {bool(initial_state[1]): initial_geometry}
        self.geom_serial[xid] = 0
        self.state[xid] = initial_state
        # If this app starts while a window is already minimized, park its
        # opacity now too.  That way a later taskbar restore starts hidden.
        if initial_state[0] and self.sync_restore and self.x:
            self.parked.add(xid)
            self.set_hidden(win, True)
        win.connect("geometry-changed", self.on_geom)
        win.connect("state-changed", self.on_state)

        if self.ready and self.open_fx and self.ok(win):
            self.log("open", win)
            held = self.sync_open
            if held:
                self.acquire(win)                   # hide at once, before it is painted
            GLib.idle_add(self._start_open, win, held)   # then read its final geometry

    def _start_open(self, win, held):
        end = tuple(win.get_geometry())
        if end[2] < MIN_WINDOW[0] or end[3] < MIN_WINDOW[1]:
            if held:
                self.release(win)
            return False
        if self.origin == "pointer":
            _, px, py = Gdk.Display.get_default().get_default_seat().get_pointer().get_position()
        else:
            mon = Gdk.Display.get_default().get_monitor_at_point(end[0] + end[2] // 2,
                                                                 end[1] + end[3] // 2)
            r = mon.get_geometry()
            px, py = r.x + r.width // 2, r.y + r.height // 2
        s = OPEN_START_SIZE
        self.play((px - s // 2, py - s // 2, s, s), end, win, held, held=held)
        return False

    def on_closed(self, screen, win):
        xid = win.get_xid()
        self.hist.pop(xid, None)
        self.geometry_cache.pop(xid, None)
        self.geom_serial.pop(xid, None)
        self.state.pop(xid, None)
        self.hidden.discard(xid)
        self.parked.discard(xid)
        self.holds.pop(xid, None)
        self.pending.pop(xid, None)

    def on_geom(self, win):
        if win.is_minimized():
            return
        xid = win.get_xid()
        g = tuple(win.get_geometry())
        h = self.hist.setdefault(xid, [])
        if not h or h[-1] != g:
            h.append(g)
            del h[:-10]

        # Cache ordinary user resizes/moves after they settle.  The short delay
        # prevents a ConfigureNotify arriving just before state-changed from
        # overwriting the geometry belonging to the previous maximize state.
        self.geom_serial[xid] = self.geom_serial.get(xid, 0) + 1
        serial = self.geom_serial[xid]

        def save_settled_geometry():
            if xid not in self.state or self.geom_serial.get(xid) != serial:
                return False
            if xid in self.pending or win.is_minimized():
                return False
            now_max = bool(win.is_maximized())
            current = tuple(win.get_geometry())
            self.geometry_cache.setdefault(xid, {})[now_max] = current
            return False

        GLib.timeout_add(180, save_settled_geometry)

    def _play_after_geometry_settles(self, win, start, sync, label):
        """Hide now, then animate to the final geometry once xfwm4 has settled.

        A state change and its resize are separate X11/Wnck notifications.  A
        short stability check avoids animating to an intermediate or stale
        rectangle (a common source of border flashes on maximize/restore).
        """
        xid = win.get_xid()
        self.transition_serial += 1
        token = self.transition_serial
        self.pending[xid] = token

        # Acquire before waiting, so the real window cannot paint underneath
        # the wireframe while the WM is applying its new geometry.
        held = bool(sync)
        if held:
            self.acquire(win)

        last = None
        stable = 0
        elapsed = 0

        def poll():
            nonlocal last, stable, elapsed

            # A closed window has already had its bookkeeping cleared.  For a
            # superseded transition on a live window, release only this hold.
            if xid not in self.state:
                return False
            if self.pending.get(xid) != token:
                if held:
                    self.release(win)
                return False

            current = tuple(win.get_geometry())
            if current == last:
                stable += 1
            else:
                stable = 0
            last = current
            elapsed += 25

            # Require three matching samples.  The first check is delayed, and
            # the timeout is a fallback for unusual WMs that keep reporting size
            # changes for an extended period.
            geometry_changed = not close(current, start, 4)
            if (stable >= 2 and elapsed >= 100 and geometry_changed) or elapsed >= 600:
                self.pending.pop(xid, None)
                if VERBOSE:
                    print("%-9s start=%r settled geometry=%r" % (label, start, current))

                # Record the final rectangle under the state that has actually
                # settled.  The next opposite transition can then use it even
                # if Wnck delivered geometry-changed before state-changed.
                final_min = bool(win.is_minimized())
                final_max = bool(win.is_maximized())
                if not final_min:
                    self.geometry_cache.setdefault(xid, {})[final_max] = current

                if current[2] < MIN_WINDOW[0] or current[3] < MIN_WINDOW[1]:
                    if held:
                        self.release(win)
                else:
                    self.play(start, current, win, sync, held=held)
                return False

            return True

        # Do not sample immediately: let xfwm4 process the state change and
        # issue its ConfigureNotify first.  After that, sample every 25 ms.
        def begin_poll():
            GLib.timeout_add(25, poll)
            return False

        GLib.timeout_add(60, begin_poll)

    def on_state(self, win, changed, new):
        xid = win.get_xid()
        old_min, old_max = self.state.get(xid, (False, False))
        now_min, now_max = win.is_minimized(), win.is_maximized()

        # Invalidate any delayed geometry save that was queued just before this
        # state notification; it may describe the new size but the old state.
        self.geom_serial[xid] = self.geom_serial.get(xid, 0) + 1
        self.state[xid] = (now_min, now_max)
        if not self.ok(win):
            # Do not leave a parked window transparent if the user disables
            # effects or moves it to an excluded workspace before restoring it.
            if not now_min and xid in self.hidden:
                self.parked.discard(xid)
                self.holds.pop(xid, None)
                self.set_hidden(win, False)
            return

        if now_min != old_min:
            self.log("minimize" if now_min else "restore", win)
            if now_min:
                self.pending.pop(xid, None)
                # Critical timing change: while the window is minimized it is
                # not visible, so set opacity now.  The property survives the
                # unmap and is already active before XFCE maps it on restore.
                if self.sync_restore and self.x:
                    self.parked.add(xid)
                    self.set_hidden(win, True)
                    if VERBOSE:
                        print("          opacity parked while minimized for next restore")
                h = self.hist.get(xid)
                start = h[-1] if h else tuple(win.get_geometry())
                self.play(start, self.target_rect(win))
            else:
                # Release the parked-minimized state before acquiring the
                # normal restore-animation hold.  This keeps overlapping effects
                # from revealing a window in the middle of its restore.
                if self.sync_restore:
                    self.parked.discard(xid)
                elif xid in self.hidden:
                    self.parked.discard(xid)
                    self.holds.pop(xid, None)
                    self.set_hidden(win, False)
                self._play_after_geometry_settles(
                    win, self.target_rect(win), self.sync_restore, "restore")
        elif now_max != old_max:
            label = "maximize" if now_max else "unmaximize"
            self.log(label, win)
            cache = self.geometry_cache.get(xid, {})
            # The previous state's last settled rectangle is authoritative.
            # Fall back to the live geometry only for windows first seen during
            # an unusual in-flight transition.
            start = cache.get(bool(old_max), tuple(win.get_geometry()))
            self._play_after_geometry_settles(win, start, self.sync, label)

    # ---- helpers ----
    def ok(self, win):
        if not self.enabled or not Gdk.Screen.get_default().is_composited():
            return False
        if win.get_window_type() not in (Wnck.WindowType.NORMAL, Wnck.WindowType.DIALOG):
            return False
        if win.is_skip_tasklist() or win.is_skip_pager():
            return False
        cls = (win.get_class_group_name() or "").lower()
        if any(c.lower() in cls for c in IGNORE_CLASSES):
            return False
        ws = win.get_workspace()   # ignore windows on other workspaces
        return win.is_pinned() or ws is None or ws == self.screen.get_active_workspace()

    def target_rect(self, win):
        """Where minimize/restore zoom to: the window's panel button if the panel
        reports it, otherwise the middle of the largest panel."""
        if self.x:
            g = self.x.icon_geometry(win.get_xid())
            if g:
                return g
        best = None
        for w in self.screen.get_windows():
            if w.get_window_type() == Wnck.WindowType.DOCK:
                g = tuple(w.get_geometry())
                if best is None or max(g[2], g[3]) > max(best[2], best[3]):
                    best = g
        if best:
            x, y, w, h = best
            if w >= h:
                return (x + w // 2 - 60, y, 120, h)
            return (x, y + h // 2 - 60, w, 120)
        r = Gdk.Display.get_default().get_monitor(0).get_geometry()
        return (r.x + r.width // 2 - 60, r.y + r.height - 30, 120, 30)

    def play(self, start, end, win=None, sync=True, held=False):
        """Run one effect. If `win` is given (and sync is on) it stays invisible
        until the effect ends. `held` means the caller already hid it."""
        hide = bool(win) and sync
        if hide and not held:
            self.acquire(win)
        if len(self.active) >= MAX_AT_ONCE or close(start, end, 4):
            if hide:
                self.release(win)
            return

        release = None
        if hide:
            done = []
            def release():                      # lets go of the window exactly once
                if not done:
                    done.append(1)
                    self.release(win)
                return False
            GLib.timeout_add(int(self.duration * 1000) + 600, release)   # safety net
            # These were in the original program for a reason: preserve the
            # repaint nudge while changing only the *timing* of the first hide.
            for ms, level in ((25, 1), (70, 0), (140, 1)):
                GLib.timeout_add(ms, self._pulse, win, level)
        try:
            self.active.append(Anim(start, end, self.duration,
                                    lambda a: self._finished(a, release)))
        except Exception:
            if release:
                release()
            raise

    def _finished(self, anim, release):
        if anim in self.active:
            self.active.remove(anim)
        if release:
            release()

    def test(self):
        disp = Gdk.Display.get_default()
        r = (disp.get_primary_monitor() or disp.get_monitor(0)).get_geometry()
        w, h = r.x + r.width, r.y + r.height
        big = (w // 2 - 250, h // 2 - 180, 500, 360)
        bar = (w // 2 - 60, h - 30, 120, 30)
        self.play((w // 2 - 16, h // 2 - 16, 32, 32), big)
        d = int(self.duration * 1000) + 250
        GLib.timeout_add(d, lambda: self.play(big, bar) or False)
        GLib.timeout_add(2 * d, lambda: self.play(bar, big) or False)


# ------------------------------------------------------------------- tray --
def build_menu(fx):
    menu = Gtk.Menu()

    def check(label, attr):
        item = Gtk.CheckMenuItem(label=label)
        item.set_active(getattr(fx, attr))
        item.connect("toggled", lambda i: setattr(fx, attr, i.get_active()))
        menu.append(item)

    def radios(options, current, setter):
        group = None
        for label, value in options:
            item = Gtk.RadioMenuItem.new_with_label(group, label)
            group = item.get_group()
            item.set_active(value == current)
            item.connect("toggled", lambda i, v=value: i.get_active() and setter(v))
            menu.append(item)

    check("Effects enabled", "enabled")
    check("Window-open effect", "open_fx")
    check("Hide window during maximize", "sync")
    check("Hide window during restore (from taskbar)", "sync_restore")
    check("Hide new window during open effect", "sync_open")
    menu.append(Gtk.SeparatorMenuItem())

    radios(list(SPEEDS.items()), fx.duration, lambda v: setattr(fx, "duration", v))
    menu.append(Gtk.SeparatorMenuItem())

    radios([("Open from: mouse pointer", "pointer"), ("Open from: screen center", "center")],
           fx.origin, lambda v: setattr(fx, "origin", v))
    menu.append(Gtk.SeparatorMenuItem())

    test = Gtk.MenuItem(label="Test effect")
    test.connect("activate", lambda i: fx.test())
    menu.append(test)

    unhide = Gtk.MenuItem(label="Unhide all windows")
    unhide.connect("activate", lambda i: fx.unstick())
    menu.append(unhide)

    quit_ = Gtk.MenuItem(label="Quit")
    quit_.connect("activate", lambda i: Gtk.main_quit())
    menu.append(quit_)

    menu.show_all()
    return menu


def make_tray(menu):
    if AppIndicator:
        ind = AppIndicator.Indicator.new("XfwmFX", ICON,
                                         AppIndicator.IndicatorCategory.APPLICATION_STATUS)
        ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        ind.set_menu(menu)
        return ind
    si = Gtk.StatusIcon.new_from_icon_name(ICON)   # older fallback
    si.set_tooltip_text("Window Effects")
    si.connect("popup-menu",
               lambda icon, btn, t: menu.popup(None, None, Gtk.StatusIcon.position_menu, icon, btn, t))
    return si


def install_autostart():
    d = os.path.expanduser("~/.config/autostart")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "XfwmFX.desktop")
    with open(path, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=XfwmFX\n"
                f'Exec=/usr/bin/python3 "{os.path.abspath(__file__)}"\n'
                f"Icon={ICON}\nX-GNOME-Autostart-enabled=true\n")
    print("Autostart entry written to", path)


def main():
    if "--autostart" in sys.argv:
        install_autostart()
        return
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        print("Warning: this needs an X11 session (XFCE default).")
    if not Gdk.Screen.get_default().is_composited():
        print("Warning: compositor is off - effects are skipped until you enable it "
              "(Settings > Window Manager Tweaks > Compositor).")
    for sig in (signal.SIGINT, signal.SIGTERM):   # quit cleanly so no window stays hidden
        signal_add(GLib.PRIORITY_DEFAULT, sig, lambda *a: Gtk.main_quit() or False)
    fx = Effects()
    tray = make_tray(build_menu(fx))  # keep a reference so it isn't garbage collected
    try:
        Gtk.main()
    finally:
        fx.restore_all()


if __name__ == "__main__":
    main()
