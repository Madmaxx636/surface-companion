"""Loads the graphics chip with a heavy shader, for the stress test. Run it as its own process in the user's session:

    python3 -m surface_companion.gpuburn SECONDS [intel|nvidia]

It needs no extra software (Qt's own OpenGL) and draws nowhere you can see. The first line it prints is a JSON object
naming the chip that really renders ({"renderer": "..."}), so the stress test can say which one it loaded rather than
assume. The last line is {"frames": N}. It always ends by itself after SECONDS, even if the app that started it is gone.
"""
from __future__ import annotations

import json
import os
import sys
import time

SIZE = 1536
VERTEX = "varying vec2 uv; void main() { uv = gl_Vertex.xy; gl_Position = gl_Vertex; }"
# Many dependent sine/cosine steps per pixel: it keeps the shader units busy and the memory almost idle, which is
# what makes a chip draw its full power.
FRAGMENT = """
varying vec2 uv;
uniform float t;
void main() {
    vec2 z = uv * 1.7;
    float acc = 0.0;
    for (int i = 0; i < 400; i++) {
        z = vec2(sin(z.x * 1.3 + z.y + t), cos(z.y * 1.7 - z.x * 0.9 + acc));
        acc += dot(z, z) * 0.001;
    }
    gl_FragColor = vec4(fract(acc), z.x * 0.5 + 0.5, z.y * 0.5 + 0.5, 1.0);
}
"""


def offload_env(which: str, env: dict | None = None) -> dict:
    """The environment that makes OpenGL use the separate NVIDIA chip (render offload) or the built-in one."""
    env = dict(os.environ if env is None else env)
    if which == "nvidia":
        env.update({"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia", "__VK_LAYER_NV_optimus": "NVIDIA_only",
                    "DRI_PRIME": "1"})
    else:
        for k in ("__NV_PRIME_RENDER_OFFLOAD", "__GLX_VENDOR_LIBRARY_NAME", "__VK_LAYER_NV_optimus", "DRI_PRIME"):
            env.pop(k, None)
    return env


def start(seconds: int, which: str, popen=None):
    """Start the load in a separate process of this user. Returns (process, info); info fills in as the process reports:
    "renderer" (the chip really used), "frames" when finished, "error" if it could not start."""
    import subprocess
    import threading
    from pathlib import Path
    info: dict = {}
    env = offload_env(which)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[1]), env.get("PYTHONPATH", "")]))
    proc = (popen or subprocess.Popen)([sys.executable, "-m", "surface_companion.gpuburn", str(seconds), which], env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")

    def read():
        try:
            for line in proc.stdout:
                try:
                    info.update(json.loads(line))
                except ValueError:
                    pass
        except (OSError, ValueError):
            pass
    threading.Thread(target=read, daemon=True).start()
    return proc, info


def verdict(which: str, info: dict) -> str:
    """One sentence about whether the load ran on the chip that was asked for; empty when all is as asked."""
    if info.get("error"):
        return f"The graphics load could not start: {info['error']}"
    r = info.get("renderer")
    if not r:
        return "The graphics load did not report which chip it used, so the graphics result may not mean anything."
    if which == "nvidia" and "nvidia" not in (r + info.get("vendor", "")).lower():
        return (f"The graphics load ran on {r}, not on the NVIDIA chip, so the NVIDIA numbers above are for an idle chip. "
                "Check that the NVIDIA driver is installed and that this session can use render offload.")
    if which == "intel" and any(k in (r + info.get("vendor", "")).lower() for k in ("nvidia",)):
        return f"The graphics load ran on {r}, not on the built-in Intel graphics."
    return ""


def main(argv: list[str]) -> int:
    seconds = max(1, min(600, int(argv[0]) if argv else 10))
    which = argv[1] if len(argv) > 1 else "intel"
    os.environ.update({k: v for k, v in offload_env(which).items() if k in ("__NV_PRIME_RENDER_OFFLOAD", "__GLX_VENDOR_LIBRARY_NAME",
                                                                          "__VK_LAYER_NV_optimus", "DRI_PRIME")})
    if which != "nvidia":
        for k in ("__NV_PRIME_RENDER_OFFLOAD", "__GLX_VENDOR_LIBRARY_NAME", "__VK_LAYER_NV_optimus", "DRI_PRIME"):
            os.environ.pop(k, None)
    from PyQt6.QtGui import QGuiApplication, QOffscreenSurface, QOpenGLContext, QSurfaceFormat
    from PyQt6.QtOpenGL import (QOpenGLFramebufferObject, QOpenGLShader, QOpenGLShaderProgram, QOpenGLVersionFunctionsFactory,
                               QOpenGLVersionProfile)

    app = QGuiApplication(["gpuburn"])        # noqa: F841 - must stay alive
    fmt = QSurfaceFormat()
    fmt.setVersion(2, 1)
    fmt.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
    surface = QOffscreenSurface()
    surface.setFormat(fmt)
    surface.create()
    ctx = QOpenGLContext()
    ctx.setFormat(fmt)
    if not ctx.create() or not ctx.makeCurrent(surface):
        print(json.dumps({"error": "No OpenGL context could be made."}), flush=True)
        return 2
    prof = QOpenGLVersionProfile()
    prof.setVersion(2, 1)
    gl = QOpenGLVersionFunctionsFactory.get(prof, ctx)
    if gl is None:
        print(json.dumps({"error": "OpenGL functions are not available."}), flush=True)
        return 2
    gl.initializeOpenGLFunctions()
    GL_RENDERER, GL_VENDOR = 0x1F01, 0x1F00
    renderer = gl.glGetString(GL_RENDERER)
    vendor = gl.glGetString(GL_VENDOR)
    print(json.dumps({"renderer": str(renderer), "vendor": str(vendor)}), flush=True)

    prog = QOpenGLShaderProgram()
    if not (prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, VERTEX)
            and prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, FRAGMENT) and prog.link()):
        print(json.dumps({"error": "The test shader did not compile: " + prog.log()}), flush=True)
        return 2
    fbo = QOpenGLFramebufferObject(SIZE, SIZE)
    fbo.bind()
    gl.glViewport(0, 0, SIZE, SIZE)
    prog.bind()
    t_loc = prog.uniformLocation("t")
    frames = 0
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        prog.setUniformValue(t_loc, frames * 0.01)
        gl.glBegin(0x0004)                    # GL_TRIANGLES: one triangle that covers the whole target
        for x, y in ((-1.0, -1.0), (3.0, -1.0), (-1.0, 3.0)):
            gl.glVertex2f(x, y)
        gl.glEnd()
        gl.glFinish()
        frames += 1
    print(json.dumps({"frames": frames}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
