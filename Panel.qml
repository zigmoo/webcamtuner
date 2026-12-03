import QtQuick
import Quickshell

Scope {
    id: root
    property var shell: null
    property var service: null
    property bool openRequested: false
    readonly property var controller: service || shell?.serviceFor("moo.webcamtuner") || null
    readonly property bool opened: controller ? controller.opened : false

    function open(_payload) {
        openRequested = true
        openWhenReady()
    }

    function openWhenReady() {
        if (!openRequested || !controller) return
        openRequested = false
        controller.open()
    }

    function close() {
        openRequested = false
        if (controller) controller.close()
    }

    onControllerChanged: openWhenReady()
}
