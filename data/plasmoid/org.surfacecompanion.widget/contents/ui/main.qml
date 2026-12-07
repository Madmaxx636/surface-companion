import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.components as PC3
import org.kde.plasma.plasma5support as P5Support
import org.kde.kirigami as Kirigami

PlasmoidItem {
    id: root

    property var st: ({ temps: [], fans: [], modes: [], mode: null, keyboard: null, book: { dtx: false } })
    property string problem: ""
    property var history: []
    readonly property string ctl: "surface-companion-ctl"

    Plasmoid.icon: "surface-companion"
    toolTipMainText: "Surface Companion"
    toolTipSubText: {
        var lines = []
        if (problem) return problem
        var t = st.temps.slice(0, 3).map(function (x) { return x.label + " " + Math.round(x.celsius) + " °C" })
        if (t.length) lines.push(t.join(" · "))
        if (st.fans.length) lines.push("Fan " + st.fans[0].rpm + " RPM")
        return lines.join("\n")
    }

    P5Support.DataSource {
        id: exec
        engine: "executable"
        connectedSources: []
        onNewData: function (source, data) {
            disconnectSource(source)
            if (source === root.ctl + " state") {
                try {
                    var r = JSON.parse(data["stdout"])
                    if (r.error) { root.problem = r.error; return }
                    root.problem = ""
                    root.st = r
                    if (r.temps.length) {
                        var h = root.history.concat([r.temps[0].celsius])
                        root.history = h.slice(-60)
                    }
                } catch (e) {
                    root.problem = "Surface Companion isn't installed or its service isn't running."
                }
            } else {
                refresh.restart()
            }
        }
    }

    function run(args) { exec.connectSource(ctl + " " + args) }

    Timer { id: refresh; interval: 400; onTriggered: root.run("state") }
    Timer {
        interval: root.expanded ? 3000 : 10000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: root.run("state")
    }

    fullRepresentation: ColumnLayout {
        id: full
        Layout.minimumWidth: Kirigami.Units.gridUnit * 20
        Layout.preferredWidth: Kirigami.Units.gridUnit * 22
        Layout.minimumHeight: Kirigami.Units.gridUnit * 14
        spacing: Kirigami.Units.largeSpacing

        Kirigami.Heading {
            text: root.st.model || "Surface Companion"
            level: 3
            Layout.fillWidth: true
        }
        PC3.Label {
            visible: root.problem !== ""
            text: root.problem
            wrapMode: Text.WordWrap
            Layout.fillWidth: true
        }

        // performance mode
        ColumnLayout {
            visible: root.st.modes.length > 0
            Layout.fillWidth: true
            RowLayout {
                Layout.fillWidth: true
                PC3.Label { text: "Performance mode"; Layout.fillWidth: true }
                PC3.Label {
                    text: root.st.auto_mode ? "Automatic" : ""
                    opacity: 0.7
                }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Kirigami.Units.smallSpacing
                Repeater {
                    model: root.st.modes
                    delegate: PC3.Button {
                        Layout.fillWidth: true
                        text: modelData.label
                        checkable: true
                        checked: root.st.mode === modelData.id
                        onClicked: root.run("profile " + modelData.id)
                    }
                }
            }
        }

        Kirigami.Separator { Layout.fillWidth: true; visible: root.st.modes.length > 0 }

        // temperatures
        Repeater {
            model: root.st.temps.slice(0, 4)
            delegate: ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                RowLayout {
                    Layout.fillWidth: true
                    PC3.Label { text: modelData.label; Layout.fillWidth: true }
                    PC3.Label { text: Math.round(modelData.celsius) + " °C" }
                }
                PC3.ProgressBar {
                    Layout.fillWidth: true
                    from: 0
                    to: modelData.crit || 100
                    value: modelData.celsius
                }
            }
        }
        Repeater {
            model: root.st.fans
            delegate: RowLayout {
                Layout.fillWidth: true
                PC3.Label { text: modelData.label; Layout.fillWidth: true }
                PC3.Label { text: modelData.rpm + " RPM" }
            }
        }

        // recent first temperature
        ColumnLayout {
            visible: root.history.length > 1
            Layout.fillWidth: true
            spacing: 2
            Canvas {
                id: spark
                Layout.fillWidth: true
                Layout.preferredHeight: Kirigami.Units.gridUnit * 2.5
                property var vals: root.history
                onValsChanged: requestPaint()
                onPaint: {
                    var c = getContext("2d")
                    c.reset()
                    var v = vals
                    if (v.length < 2) return
                    var lo = Math.min.apply(null, v), hi = Math.max.apply(null, v)
                    if (hi - lo < 10) { var m = (hi + lo) / 2; lo = m - 5; hi = m + 5 }
                    c.strokeStyle = Kirigami.Theme.highlightColor
                    c.lineWidth = 2
                    c.beginPath()
                    for (var i = 0; i < v.length; i++) {
                        var x = width * i / (v.length - 1)
                        var y = 3 + (height - 6) * (1 - (v[i] - lo) / (hi - lo))
                        if (i === 0) c.moveTo(x, y); else c.lineTo(x, y)
                    }
                    c.stroke()
                }
            }
            PC3.Label {
                text: (root.st.temps.length ? root.st.temps[0].label : "") + ", last few minutes"
                opacity: 0.7
                font: Kirigami.Theme.smallFont
            }
        }

        // keyboard backlight
        ColumnLayout {
            visible: root.st.keyboard !== null
            Layout.fillWidth: true
            RowLayout {
                Layout.fillWidth: true
                PC3.Label { text: "Keyboard backlight"; Layout.fillWidth: true }
                PC3.Label {
                    text: root.st.keyboard ? ["Off", "Low", "Medium", "High"][Math.min(kb.value, 3)] : ""
                    opacity: 0.7
                }
            }
            PC3.Slider {
                id: kb
                Layout.fillWidth: true
                from: 0
                to: root.st.keyboard ? root.st.keyboard.max : 3
                stepSize: 1
                snapMode: PC3.Slider.SnapAlways
                value: root.st.keyboard ? root.st.keyboard.value : 0
                onMoved: root.run("keyboard " + Math.round(value))
            }
        }

        RowLayout {
            Layout.fillWidth: true
            PC3.Button {
                visible: root.st.book.dtx
                enabled: root.st.book.mode !== "tablet"
                text: "Detach screen…"
                onClicked: { root.expanded = false; root.run("detach") }
            }
            Item { Layout.fillWidth: true }
            PC3.Button {
                text: "Open Surface Companion"
                onClicked: { root.expanded = false; root.run("open") }
            }
        }
    }
}
