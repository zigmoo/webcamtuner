# Changelog

## Capture and runtime changes

### Concurrent camera use

The persistent user-session producer allows independent consumers without capturing the physical camera twice. Native Zoom rendering and two independent synthetic transport readers have passed. Actual Teams/Zoom concurrency and the Meet/Chat acceptance matrix remain open. Do not infer app compatibility from a source merely appearing in a menu.

### Shared physical capture

Physical capture uses the session PipeWire camera node matched by api.v4l2.path and object.serial. MJPEG capture uses libjpeg-turbo and skips packets that contain decode warnings, including missing scan data that can otherwise produce a horizontal tear. Raw YUYV/NV12 modes retain their native format and use the delivered buffer’s row layout. The selected native resolution and frame rate are retained. The compositor reads the latest complete frame and reports a capture failure if fresh frames stop arriving. Starting through Setup or IPC also requests preview while the editor is open. Composite output continues independently when the editor is hidden.

### Native helper shutdown

The publisher’s confirmed SIGSEGV is in the oneTBB libtcm topology destructor immediately after hwloc_topology_destroy while a TBB worker dlcloses that library. Keep a loader reference by preloading libtcm only in WebcamTuner processing helpers, preserving existing preload libraries and camera-adapter preload across readback re-exec. Skip the pin when libtcm is absent; a task-scoped optional library path permits testing the exact affected native libraries without replacing host packages. Reference: https://github.com/frankier/tbb-tcm-exit-race . Remote Zbook test copied affected libtbb/libtcm into a private test directory and completed30 native oneTBB workloads/exits through the wrapper without crashes. The host’s older TBB lacks libtcm, explaining the initial test’s missing-preload assertion; no host library replacement was done.

### Preview and setup verification

Live BRIO 4K effects fell short of 24/30 fresh FPS on the development host.

Setup was tested with empty WebcamTuner data and cache folders and hidden system plugins on the development host. A clean Omarchy VM release check remained pending.

### Mirror behavior

Mirror is on by default, the opposite of the original unmirrored preview.

## Remotes navigation — 0.10.1

Remotes is off by default and appears immediately before About when enabled. Browsing the tab leaves the current camera and live output in place until you explicitly connect. Developer UI tests cover discovery, source selection and navigation. The opt-in live test in `tests/remote_compositor_live.py` takes two test hosts and device paths through its environment variables and uses a separate publisher.

## Remote cameras — version 0.10.0 (DIL-3498)

Added remote camera discovery and SSH capture through `webcam_tool`. Remote audio routing was outside this release.

Verification: both DIL-3494 removable Logitechs delivered fresh SSH video. A separate test publisher switched between them, retained the old source after a missing-camera request and switched back. Two independent PipeWire consumers received changing frames without replacing the publisher. Production camera output and profiles were not used as test fixtures. See task evidence for measured rates, startup time, gaps, checks and remaining platform limits.

## Toolbar and guide refinements (v0.6.2)

The fixed title bar optically centers the title lettering and uses geometric grip, minimize and close icons so font baselines cannot shift their visible centers. On Omarchy, collapse/expand applies an explicit, guarded Hyprland resize to this window after its size hints settle; preferred FloatingWindow dimensions alone do not resize a visible native window. The minimize regression clicks the real toolbar button, holds the title-strip state for nearly two seconds without a hide/remap, expands, and closes. Native Wayland verifies the restored height.

Use in other apps is a disclosure section, folded by default. Its heading and current publication status remain visible; click the heading to reveal or hide the setup guide. This display preference does not alter the saved camera profile.

## Autostart camera (v0.6)

The Autostart camera checkbox sits directly below Restore this profile when WebcamTuner starts. It defaults on for new and older profiles and is saved per profile. A checkbox click waits for the controller to save and read back the choice before changing its checked state; errors leave the last confirmed choice in place. Saving this preference preserves unrelated unsaved edits.

Each window open requests one shared-output and preview start after the remembered camera is confirmed and, in Image mode, the background image is ready. Closing the window stops preview. With autostart disabled, opening leaves the camera off and the manual Preview camera button works as before. Stop Camera cancels automatic startup for the current open session; inventory refreshes do not turn it back on. A missing camera can satisfy the pending startup request when connected. Failed previews do not retry automatically. Enabling Autostart camera in an open window starts preview once ready; disabling it controls future opens without interrupting an already running preview.

## Floating palette controls (v0.6)

A fixed 42-pixel title bar keeps the grip, WebcamTuner title, minimize/expand control, and close × visible above scrolling content. Drag the grip or title area to move the window. As in Revelator floating ActionPanel palettes, minimize collapses the body to its title bar; expand restores the previous size. A double-click on the drag area also toggles collapse. Preview keeps running while collapsed, and unsaved edits stay in memory. Close × hides the window and stops preview while keeping the draft for reopening through the bar icon. Opening from the bar expands a collapsed window.

## Automatic webcam selection (v0.5)

WebcamTuner remembers camera selections immediately, independently of the profile Save button. On startup it restores the most recently selected webcam using its stable USB by-id identifier, resolving the current video node. If only one ordinary webcam is connected, it selects that camera automatically. With several cameras and no usable history, it uses the saved profile camera, then the OS default, then an available camera. Hotplug keeps a still-available current camera; unplugging it selects an available replacement. No-camera state gives a connection message. Secondary infrared/metadata UVC endpoints are excluded from the normal webcam list, so a BRIO's extra endpoint does not create an unnecessary choice.

Selection changes are saved and read back before the selected state is finalized. They preserve unrelated unsaved framing adjustments. Opening the window starts shared output and its preview once camera selection is confirmed if Autostart camera is enabled. With the option disabled, Preview camera starts it manually. Tests cover the sole-camera default, immediate persistence, restoration after device renumbering, unplug fallback, IR filtering, and confirmed camera state. The startup checks cover both disabled capture and an enabled real-camera preview delivering a processed frame.
