# XfwmFX — Classic Window Effects for XFCE

A lightweight Python tray utility that brings classic wireframe "zoom rectangle" animations to **Xfwm4** (XFCE on X11) when windows open, minimize, restore, maximize, or un-maximize.

![XfwmFX demo](XfwmFX.gif)

## Features
* Wireframe zoom-rectangle trails for opening, minimizing, restoring, and maximizing windows
* Smooth compositor opacity sync so the real window appears right as the wireframe lands
* System tray menu to toggle effects, adjust animation speed (`Fast`, `Normal`, `Slow`), choose open origin (`mouse pointer` or `screen center`), test effects, or unhide windows
* Lightweight single-script design using GTK3, Wnck, Cairo, and `libX11`

## Requirements
* **XFCE on X11** (tested on **Xubuntu 26.04**)
* **Xfwm4 Compositor enabled:** `Settings Manager > Window Manager Tweaks > Compositor`

## Installation & Usage

1. Clone or download this repository and open a terminal in its folder:

   chmod +x install.sh run.sh

2. Install the required system packages (one-time setup):

   ./install.sh

3. Run XfwmFX:

   ./run.sh

4. *(Optional)* Start automatically on login:

   ./run.sh --autostart

To see debug output in the terminal for which windows trigger effects, run `./run.sh --verbose`.

## License
MIT
