import math
import time
from typing import List, Tuple

try:
    from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer
    from PySide6.QtGui import (
        QColor,
        QFont,
        QImage,
        QPainter,
        QSurfaceFormat,
        QVector2D,
        QVector3D,
        QVector4D,
    )
    from PySide6.QtOpenGL import (
        QOpenGLFramebufferObject,
        QOpenGLFramebufferObjectFormat,
        QOpenGLShader,
        QOpenGLShaderProgram,
        QOpenGLTexture,
        QOpenGLVertexArrayObject,
        QOpenGLVersionFunctionsFactory,
        QOpenGLVersionProfile,
    )
    from PySide6.QtOpenGLWidgets import QOpenGLWidget
except ImportError:
    from PyQt6.QtCore import QEvent, QObject, QPointF, Qt, QTimer
    from PyQt6.QtGui import (
        QColor,
        QFont,
        QImage,
        QPainter,
        QSurfaceFormat,
        QVector2D,
        QVector3D,
        QVector4D,
    )
    from PyQt6.QtOpenGL import (
        QOpenGLFramebufferObject,
        QOpenGLFramebufferObjectFormat,
        QOpenGLShader,
        QOpenGLShaderProgram,
        QOpenGLTexture,
        QOpenGLVertexArrayObject,
        QOpenGLVersionFunctionsFactory,
        QOpenGLVersionProfile,
    )
    from PyQt6.QtOpenGLWidgets import QOpenGLWidget


MAX_COLORS = 8
MAX_CLICKS = 4
MAX_TRAIL = 24
CLICK_LIFE = 1.2
TRAIL_LIFE = 0.7
TRAIL_STEP = 0.015
INTRO_SECONDS = 2.0

ATLAS_CELL_W = 60
ATLAS_CELL_H = 100
ATLAS_COLUMNS = 16
FONT_SCALE = 0.78

SHAPES = {"horizon": 0, "pinch": 1, "rise": 2, "eclipse": 3}
CLICK_EFFECTS = {"none": 0, "wave": 1, "burst": 2}

# Palet terkalibrasi khusus Nudo (Dark Charcoal -> Champagne Sand)
NUDO_COLORS = ["#111210", "#1A1B16", "#4A3F2D", "#D6BE96"]
DEFAULT_CHARACTERS = " =+xX0S8#@"

VERTEX_SHADER = """#version 330 core
out vec2 vUv;
void main() {
    vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
    vUv = p;
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
"""

COMMON_GLSL = """
float hash12(vec2 p) {
    vec3 q = fract(vec3(p.xyx) * 0.1031);
    q += dot(q, q.yzx + 33.33);
    return fract((q.x + q.y) * q.z);
}
"""

FIELD_FRAGMENT_SHADER = f"""#version 330 core
uniform float uAspect;
uniform float uTime;
uniform int uShape;
uniform vec3 uRamp[8];
uniform int uCount;
uniform float uScale;
uniform float uSoftness;
uniform float uFlow;
uniform vec2 uSeed;
uniform float uIntro;
uniform float uFrame;

in vec2 vUv;
out vec4 outColor;
{COMMON_GLSL}

vec2 hash22(vec2 p) {{
    vec3 q = fract(vec3(p.xyx) * vec3(0.1031, 0.103, 0.0973));
    q += dot(q, q.yzx + 33.33);
    return fract((q.xx + q.yz) * q.zy) * 2.0 - 1.0;
}}

float noise(vec2 p) {{
    vec2 i = floor(p);
    vec2 f = fract(p);
    vec2 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
    float a = dot(hash22(i), f);
    float b = dot(hash22(i + vec2(1.0, 0.0)), f - vec2(1.0, 0.0));
    float c = dot(hash22(i + vec2(0.0, 1.0)), f - vec2(0.0, 1.0));
    float d = dot(hash22(i + vec2(1.0, 1.0)), f - vec2(1.0, 1.0));
    return 0.5 + 0.5 * mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}}

vec3 labToRgb(vec3 lab) {{
    float l = lab.x + 0.3963377774 * lab.y + 0.2158037573 * lab.z;
    float m = lab.x - 0.1055613458 * lab.y - 0.0638541728 * lab.z;
    float s = lab.x - 0.0894841775 * lab.y - 1.2914855480 * lab.z;
    l = l * l * l;
    m = m * m * m;
    s = s * s * s;
    return vec3(
         4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
        -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
        -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    );
}}

vec3 encode(vec3 c) {{
    c = clamp(c, 0.0, 1.0);
    return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c));
}}

vec3 horizon(vec2 p, float time, out float order) {{
    float span = 0.5 * max(uAspect, 1.0);
    float x = p.x / span;
    float arch = -0.17 - 0.2 * x * x + 0.02 * sin(time * 0.6);
    float soft = mix(0.05, 0.22, uSoftness);
    float edge = p.y - arch;
    float rim = 0.38 * smoothstep(-soft, 0.42, edge);
    vec2 sun = vec2(0.08 * sin(time * 0.31) * span, 0.58);
    float spread = length((p - sun) / vec2(0.95 * span, 0.75));
    float sky = mix(0.55, 1.0, smoothstep(0.2, 0.95, spread));
    order = clamp(edge * 1.3, 0.0, 1.0);
    return vec3(rim, sky, smoothstep(0.18, 0.62, edge));
}}

vec3 pinch(vec2 p, float time, out float order) {{
    float span = 0.5 * max(uAspect, 0.75);
    float x = p.x / span;
    float sway = 0.02 * sin(x * 1.7 + time * 0.55);
    float breathe = 1.0 + 0.06 * sin(time * 0.8);
    float width = (0.13 + 0.22 * x * x) * breathe * mix(0.85, 1.2, uSoftness);
    float y = abs(p.y - sway) / width;
    float t = exp(-pow(y, 2.2)) * (0.42 + 0.58 * exp(-x * x * 1.8));
    order = clamp(abs(p.y - sway) * 2.4 + abs(x) * 0.3, 0.0, 1.0);
    return vec3(t, t, 0.0);
}}

vec3 rise(vec2 p, float time, out float order) {{
    float wide = max(uAspect, 0.9);
    vec2 center = vec2(0.05 * sin(time * 0.45) * wide, -0.7);
    vec2 radius = vec2(0.82 * wide, 0.64 * (1.0 + 0.04 * sin(time * 0.8)));
    float d = length((p - center) / radius);
    float soft = mix(0.6, 1.15, uSoftness);
    float t = clamp(pow(clamp(1.0 - d, 0.0, 1.0), soft) * 1.35, 0.0, 1.0);
    order = clamp((d - 0.2) * 1.3, 0.0, 1.0);
    return vec3(t, t, 0.0);
}}

vec3 eclipse(vec2 p, float time, out float order) {{
    float fit = min(1.0, uAspect * 1.25);
    float r = 0.23 * fit * (1.0 + 0.015 * sin(time * 0.9));
    float angle = atan(p.y, p.x);
    float rays = noise(vec2(cos(angle), sin(angle)) * 2.2 + time * 0.08) * 0.8 + 0.6;
    float d = length(p) - r;
    float reach = mix(0.07, 0.15, uSoftness) * rays * fit;
    float t = smoothstep(-0.006, 0.006 + 0.02 * uSoftness, d) * exp(-max(d, 0.0) / reach);
    order = clamp(d * 2.0, 0.0, 1.0);
    return vec3(t, t, 0.0);
}}

vec4 tone(float t) {{
    float x = smoothstep(0.3, 1.0, t) * float(uCount - 1);
    int index = int(floor(x));
    return vec4(mix(uRamp[index], uRamp[min(index + 1, uCount - 1)], fract(x)), smoothstep(0.0, 0.38, t));
}}

void main() {{
    vec2 p = (vUv - 0.5) * vec2(uAspect, 1.0);
    float time = uTime;
    vec2 q = p / uScale;
    vec2 warp = vec2(
        noise(q * 1.6 + uSeed + vec2(0.0, time * 0.3)),
        noise(q * 1.6 + uSeed.yx + vec2(4.3, -time * 0.24))
    ) - 0.5;
    q += warp * uFlow * (uShape == 3 ? 0.04 : 0.18);

    float order = 0.0;
    vec3 shape;
    if (uShape == 0) shape = horizon(q, time, order);
    else if (uShape == 1) shape = pinch(q, time, order);
    else if (uShape == 2) shape = rise(q, time, order);
    else shape = eclipse(q, time, order);

    float reveal = clamp((uIntro * 1.45 - order) / 0.45, 0.0, 1.0);
    reveal = reveal * reveal * (3.0 - 2.0 * reveal);

    vec2 t = clamp(shape.xy * mix(0.7, 1.0, reveal), 0.0, 1.0);
    vec4 mixed = mix(tone(t.x), tone(t.y), shape.z);
    vec3 color = encode(labToRgb(mixed.rgb));
    float alpha = mixed.a * reveal;
    float dither = (hash12(gl_FragCoord.xy + uFrame * 13.7) - 0.5) / 255.0;
    outColor = clamp(vec4(color * alpha + dither, alpha + dither), 0.0, 1.0);
}}
"""

COMPOSITE_FRAGMENT_SHADER = f"""#version 330 core
uniform sampler2D uField;
uniform sampler2D uAtlas;
uniform vec2 uResolution;
uniform vec2 uCell;
uniform vec2 uOffset;
uniform vec2 uAtlasGrid;
uniform float uCount;
uniform float uDensity;
uniform float uOpacity;
uniform float uFlicker;
uniform float uDepth;
uniform float uGlyphTime;
uniform float uSeedValue;
uniform float uGradient;
uniform float uGrain;
uniform float uFrame;
uniform float uAspect;
uniform vec3 uBgBase;
uniform vec4 uTrail[24];
uniform float uRadius;
uniform vec4 uClicks[4];
uniform int uClickEffect;
uniform float uIntro;

in vec2 vUv;
out vec4 outColor;
{COMMON_GLSL}

float sampleGlyph(float index, vec2 local, vec2 coord, float soft) {{
    float column = mod(index, uAtlasGrid.x);
    float row = floor(index / uAtlasGrid.x);
    vec2 atlasUv = vec2((column + local.x) / uAtlasGrid.x, (row + 1.0 - local.y) / uAtlasGrid.y);
    vec2 continuous = coord / uAtlasGrid;
    float scale = exp2(soft);
    return textureGrad(uAtlas, atlasUv, dFdx(continuous) * scale, dFdy(continuous) * scale).a;
}}

vec4 glyphAt(vec2 px) {{
    vec2 coord = (px - uOffset) / uCell;
    vec2 cell = floor(coord);
    vec2 local = coord - cell;
    vec2 uv = clamp(((cell + 0.5) * uCell + uOffset) / uResolution, vec2(0.0), vec2(1.0));
    vec4 field = texture(uField, uv);
    float luma = dot(field.rgb, vec3(0.2126, 0.7152, 0.0722));
    float pick = hash12(cell + uSeedValue * 7.31);
    float level = hash12(cell * 1.73 + 4.1 + uSeedValue);
    float tick = floor(uGlyphTime * 9.0 + level * 9.0);
    float wobble = (hash12(cell * 2.31 + tick * 17.7) - 0.5) * uFlicker * 0.4 + (level - 0.5) * 0.1;
    float tone = clamp(pow(luma, 0.75) + wobble, 0.0, 1.0);
    float index = floor(tone * (uCount - 1.0) + 0.5);

    vec2 p = (uv - 0.5) * vec2(uAspect, 1.0);
    float scramble = 0.0;
    for (int i = 0; i < 24; i++) {{
        vec4 point = uTrail[i];
        if (point.z <= 0.0) continue;
        vec2 d = p - point.xy;
        scramble = max(scramble, point.z * exp(-dot(d, d) / (uRadius * uRadius)));
    }}
    for (int i = 0; i < 4; i++) {{
        vec4 c = uClicks[i];
        if (c.w <= 0.0) continue;
        float d = length(p - c.xy);
        if (uClickEffect == 1) {{
            scramble = max(scramble, exp(-pow((d - c.z * 0.75) / 0.06, 2.0)) * c.w);
        }} else if (uClickEffect == 2) {{
            float size = 0.08 + 0.22 * (1.0 - exp(-c.z * 5.0));
            scramble = max(scramble, (1.0 - smoothstep(size * 0.6, size, d)) * c.w);
        }}
    }}

    float decode = max(scramble, 1.0 - uIntro);
    if (decode > 0.02) {{
        float frame = floor(uGlyphTime * 20.0);
        if (hash12(cell * 3.7 + frame * 5.3) < decode * 1.25) {{
            index = 1.0 + floor(hash12(cell + frame * 1.37) * (uCount - 1.0));
        }}
    }}

    float present = step(pick, uDensity * mix(1.0, 0.3 + tone * 1.1, 0.55));
    float cutoff = smoothstep(0.02, 0.09, luma);
    float focus = step(hash12(cell * 0.71 + 9.2 + uSeedValue), uDepth);
    float coverage = sampleGlyph(index, local, coord, focus * 1.2);
    float alpha = uOpacity * present * cutoff * coverage * mix(1.0, 0.35 + 0.65 * level, 0.55) * (1.0 - focus * 0.5);

    vec3 light = field.rgb * 0.65 + vec3(0.04) * field.a;
    return vec4(light * alpha, 0.65 * field.a * alpha);
}}

void main() {{
    vec4 base = texture(uField, vUv) * uGradient;
    vec4 glyph = glyphAt(gl_FragCoord.xy);
    vec3 color = uBgBase + base.rgb + glyph.rgb;
    float grain = (hash12(gl_FragCoord.xy + uFrame * vec2(17.0, 59.0)) + hash12(gl_FragCoord.xy * 1.31 + uFrame * 7.0) - 1.0) * uGrain;
    color += grain * 0.35;
    outColor = vec4(clamp(color, 0.0, 1.0), 1.0);
}}
"""


def _srgb_to_linear(v: float) -> float:
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _hex_to_oklab(hex_color: str) -> Tuple[float, float, float]:
    c = QColor(hex_color)
    lr = _srgb_to_linear(c.redF())
    lg = _srgb_to_linear(c.greenF())
    lb = _srgb_to_linear(c.blueF())
    l = math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb)
    m = math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb)
    s = math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb)
    return (
        0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
    )


class GradientAsciiBackground(QOpenGLWidget):
    """
    Background GPU-accelerated GradientASCII untuk Nudo.
    Berjalan 100% di shader OpenGL tanpa memblokir event mouse widget di atasnya.
    """

    def __init__(
        self,
        parent=None,
        colors: List[str] = None,
        bg_base: str = "#111210",
        shape: str = "horizon",
        characters: str = DEFAULT_CHARACTERS,
        cell_size: float = 18.0,
        density: float = 0.72,
        glyph_opacity: float = 0.15,
        gradient_opacity: float = 0.28,
        speed: float = 0.25,
        flicker: float = 0.15,
        softness: float = 0.65,
        scale: float = 1.15,
        flow: float = 0.45,
        grain: float = 0.04,
        mouse_interaction: bool = True,
        scramble_radius: float = 0.11,
        click_effect: str = "wave",
        target_fps: int = 60,
    ):
        fmt = QSurfaceFormat()
        # PyQt6 only exposes glBindFramebuffer through the 4.1 core functions
        # class, so the context asks for 4.1; the shaders stay #version 330 core.
        fmt.setVersion(4, 1)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setSwapBehavior(QSurfaceFormat.SwapBehavior.DoubleBuffer)
        fmt.setSwapInterval(1)
        QSurfaceFormat.setDefaultFormat(fmt)

        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        palette = (colors or NUDO_COLORS)[:MAX_COLORS]
        self.colors = palette if len(palette) > 1 else [palette[0], palette[0]]
        self.bg_base = QColor(bg_base)
        self.shape = SHAPES.get(shape, 0)
        self.characters = characters or DEFAULT_CHARACTERS
        self.cell_size = max(6.0, min(64.0, cell_size))
        self.density = max(0.0, min(1.0, density))
        self.glyph_opacity = max(0.0, min(1.0, glyph_opacity))
        self.gradient_opacity = max(0.0, min(1.0, gradient_opacity))
        self.speed = max(0.0, speed)
        self.flicker = max(0.0, min(1.0, flicker))
        self.softness = max(0.0, min(1.0, softness))
        self.scale = max(0.4, min(2.5, scale))
        self.flow = max(0.0, min(2.0, flow))
        self.grain = max(0.0, min(0.4, grain))
        self.mouse_interaction = mouse_interaction
        self.scramble_radius = max(0.02, min(0.4, scramble_radius))
        self.click_effect = CLICK_EFFECTS.get(click_effect, 1)

        self._ramp = [_hex_to_oklab(c) for c in self.colors]
        self._trail: List[List[float]] = []  # [x, y, age]
        self._clicks: List[List[float]] = []  # [x, y, age]
        self._time = 0.0
        self._glyph_time = 0.0
        self._intro = 0.0
        self._grain_clock = 0.0
        self._frame_seed = 0.0
        self._last_tick = time.perf_counter()

        self._gl = None
        self._vao: QOpenGLVertexArrayObject | None = None
        self._field_prog: QOpenGLShaderProgram | None = None
        self._comp_prog: QOpenGLShaderProgram | None = None
        self._field_fbo: QOpenGLFramebufferObject | None = None
        self._atlas_tex: QOpenGLTexture | None = None
        self._atlas_count = 1
        self._atlas_grid = (1, 1)

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(max(8, int(1000 / max(15, target_fps))))

        if parent is not None:
            parent.installEventFilter(self)

    def set_colors(self, colors: List[str], bg_base: str | None = None) -> None:
        self.set_palette(colors, bg_base if bg_base is not None else self.bg_base.name())

    def set_palette(self, colors: List[str], bg_base: str) -> None:
        palette = (colors or NUDO_COLORS)[:MAX_COLORS]
        self.colors = palette if len(palette) > 1 else [palette[0], palette[0]]
        self._ramp = [_hex_to_oklab(c) for c in self.colors]
        self.bg_base = QColor(bg_base)
        self.update()

    def set_shape(self, shape: str) -> None:
        self.shape = SHAPES.get(shape, 0)
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not self.mouse_interaction or not self.isVisible():
            return False
        etype = event.type()
        if etype in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            gpos = event.globalPosition() if hasattr(event, "globalPosition") else QPointF(event.globalPos())
            self._push_pointer(self.mapFromGlobal(gpos.toPoint()), clicked=False)
        elif etype == QEvent.Type.MouseButtonPress:
            gpos = event.globalPosition() if hasattr(event, "globalPosition") else QPointF(event.globalPos())
            self._push_pointer(self.mapFromGlobal(gpos.toPoint()), clicked=True)
        return False

    def _push_pointer(self, local_pos, clicked: bool) -> None:
        w = max(1, self.width())
        h = max(1, self.height())
        nx = local_pos.x() / w
        ny = 1.0 - (local_pos.y() / h)
        if not (0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
            return
        aspect = w / h
        px = (nx - 0.5) * aspect
        py = ny - 0.5

        if clicked and self.click_effect > 0:
            self._clicks.insert(0, [px, py, 0.0])
            del self._clicks[MAX_CLICKS:]
            return

        if self._trail:
            hx, hy, hage = self._trail[0]
            gap = math.hypot(px - hx, py - hy)
            if gap < TRAIL_STEP:
                return
            if hage < 0.1:
                steps = min(6, int(gap / (TRAIL_STEP * 2.0)))
                for i in range(1, steps + 1):
                    k = i / (steps + 1)
                    self._trail.insert(0, [hx + (px - hx) * k, hy + (py - hy) * k, 0.0])
        self._trail.insert(0, [px, py, 0.0])
        del self._trail[MAX_TRAIL:]

    def _build_atlas(self) -> None:
        chars = list(dict.fromkeys(c for c in self.characters if c not in ("\n", "\r")))
        if not chars:
            chars = [" "]
        cols = min(ATLAS_COLUMNS, len(chars))
        rows = math.ceil(len(chars) / cols)
        img = QImage(ATLAS_CELL_W * cols, ATLAS_CELL_H * rows, QImage.Format.Format_RGBA8888)
        img.fill(Qt.GlobalColor.transparent)

        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setWeight(QFont.Weight.Light)
        font.setPixelSize(round(ATLAS_CELL_H * FONT_SCALE))
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 255))

        for idx, ch in enumerate(chars):
            col = idx % cols
            row = idx // cols
            rect_x = col * ATLAS_CELL_W
            rect_y = row * ATLAS_CELL_H
            painter.drawText(rect_x, rect_y, ATLAS_CELL_W, ATLAS_CELL_H, Qt.AlignmentFlag.AlignCenter, ch)
        painter.end()

        if self._atlas_tex is not None:
            self._atlas_tex.destroy()
        self._atlas_tex = QOpenGLTexture(img)
        self._atlas_tex.setMinificationFilter(QOpenGLTexture.Filter.LinearMipMapLinear)
        self._atlas_tex.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
        self._atlas_tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        self._atlas_count = len(chars)
        self._atlas_grid = (cols, rows)

    def _compile_program(self, frag_src: str) -> QOpenGLShaderProgram:
        prog = QOpenGLShaderProgram(self)
        prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, VERTEX_SHADER)
        prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, frag_src)
        if not prog.link():
            raise RuntimeError(f"Shader link error:\n{prog.log()}")
        return prog

    def initializeGL(self) -> None:
        profile = QOpenGLVersionProfile()
        profile.setVersion(4, 1)
        profile.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        self._gl = QOpenGLVersionFunctionsFactory.get(profile, self.context())
        self._gl.initializeOpenGLFunctions()
        self._vao = QOpenGLVertexArrayObject(self)
        self._vao.create()
        self._field_prog = self._compile_program(FIELD_FRAGMENT_SHADER)
        self._comp_prog = self._compile_program(COMPOSITE_FRAGMENT_SHADER)
        self._build_atlas()
        self._ensure_fbo()

    def _ensure_fbo(self) -> None:
        dpr = self.devicePixelRatioF()
        fw = max(1, round((self.width() * dpr) / 2.0))
        fh = max(1, round((self.height() * dpr) / 2.0))
        if self._field_fbo and self._field_fbo.width() == fw and self._field_fbo.height() == fh:
            return
        fmt = QOpenGLFramebufferObjectFormat()
        fmt.setInternalTextureFormat(0x8058)  # GL_RGBA8
        self._field_fbo = QOpenGLFramebufferObject(fw, fh, fmt)

    def resizeGL(self, w: int, h: int) -> None:
        self._ensure_fbo()

    def _on_tick(self) -> None:
        if not self.isVisible():
            return
        now = time.perf_counter()
        dt = max(0.001, min(0.05, now - self._last_tick))
        self._last_tick = now

        self._time += dt * self.speed * 0.5
        self._glyph_time += dt * max(self.speed, 0.15)
        if self._intro < 1.0:
            self._intro = min(1.0, self._intro + dt / INTRO_SECONDS)

        self._grain_clock += dt
        if self._grain_clock > 1.0 / 24.0:
            self._grain_clock = 0.0
            self._frame_seed = (self._frame_seed + 1.0) % 97.0

        for pt in self._trail:
            pt[2] += dt
        while self._trail and self._trail[-1][2] > TRAIL_LIFE:
            self._trail.pop()

        for ck in self._clicks:
            ck[2] += dt
        while self._clicks and self._clicks[-1][2] > CLICK_LIFE:
            self._clicks.pop()

        self.update()

    def paintGL(self) -> None:
        if not (self._gl and self._field_prog and self._comp_prog and self._field_fbo and self._atlas_tex and self._vao):
            return
        gl = self._gl
        dpr = self.devicePixelRatioF()
        pw = max(1, round(self.width() * dpr))
        ph = max(1, round(self.height() * dpr))
        aspect = pw / ph

        self._vao.bind()
        gl.glDisable(0x0BE2)  # GL_BLEND

        # Pass 1: Oklab organic gradient field (half-res)
        self._field_fbo.bind()
        gl.glViewport(0, 0, self._field_fbo.width(), self._field_fbo.height())
        self._field_prog.bind()
        self._field_prog.setUniformValue("uAspect", float(aspect))
        self._field_prog.setUniformValue("uTime", float(self._time))
        self._field_prog.setUniformValue("uShape", int(self.shape))
        ramp_vecs = [QVector3D(*c) for c in self._ramp]
        self._field_prog.setUniformValueArray("uRamp", ramp_vecs)
        self._field_prog.setUniformValue("uCount", len(self._ramp))
        self._field_prog.setUniformValue("uScale", float(self.scale))
        self._field_prog.setUniformValue("uSoftness", float(self.softness))
        self._field_prog.setUniformValue("uFlow", float(self.flow))
        self._field_prog.setUniformValue("uSeed", QVector2D(0.0, 0.0))
        self._field_prog.setUniformValue("uIntro", float(self._intro))
        self._field_prog.setUniformValue("uFrame", float(self._frame_seed))
        gl.glDrawArrays(0x0004, 0, 3)  # GL_TRIANGLES
        self._field_prog.release()
        self._field_fbo.release()

        # Pass 2: ASCII glyph sampling & composite (full-res)
        gl.glBindFramebuffer(0x8D40, self.defaultFramebufferObject())  # GL_FRAMEBUFFER
        gl.glViewport(0, 0, pw, ph)
        self._comp_prog.bind()

        gl.glActiveTexture(0x84C0)  # GL_TEXTURE0
        gl.glBindTexture(0x0DE1, self._field_fbo.texture())  # GL_TEXTURE_2D
        self._comp_prog.setUniformValue("uField", 0)

        gl.glActiveTexture(0x84C1)  # GL_TEXTURE1
        self._atlas_tex.bind()
        self._comp_prog.setUniformValue("uAtlas", 1)

        cell_h = self.cell_size * dpr
        cell_w = cell_h * (ATLAS_CELL_W / ATLAS_CELL_H)
        off_x = (pw - math.ceil(pw / cell_w) * cell_w) / 2.0
        off_y = (ph - math.ceil(ph / cell_h) * cell_h) / 2.0

        self._comp_prog.setUniformValue("uResolution", QVector2D(pw, ph))
        self._comp_prog.setUniformValue("uCell", QVector2D(cell_w, cell_h))
        self._comp_prog.setUniformValue("uOffset", QVector2D(off_x, off_y))
        self._comp_prog.setUniformValue("uAtlasGrid", QVector2D(*self._atlas_grid))
        self._comp_prog.setUniformValue("uCount", float(self._atlas_count))
        self._comp_prog.setUniformValue("uDensity", float(self.density))
        self._comp_prog.setUniformValue("uOpacity", float(self.glyph_opacity))
        self._comp_prog.setUniformValue("uFlicker", float(self.flicker))
        self._comp_prog.setUniformValue("uDepth", 0.0)
        self._comp_prog.setUniformValue("uGlyphTime", float(self._glyph_time))
        self._comp_prog.setUniformValue("uSeedValue", 0.0)
        self._comp_prog.setUniformValue("uGradient", float(self.gradient_opacity))
        self._comp_prog.setUniformValue("uGrain", float(self.grain))
        self._comp_prog.setUniformValue("uFrame", float(self._frame_seed))
        self._comp_prog.setUniformValue("uAspect", float(aspect))
        self._comp_prog.setUniformValue(
            "uBgBase", QVector3D(self.bg_base.redF(), self.bg_base.greenF(), self.bg_base.blueF())
        )
        self._comp_prog.setUniformValue("uRadius", float(self.scramble_radius))
        self._comp_prog.setUniformValue("uClickEffect", int(self.click_effect))
        self._comp_prog.setUniformValue("uIntro", float(self._intro))

        trail_vecs = []
        for i in range(MAX_TRAIL):
            if i < len(self._trail):
                tx, ty, tage = self._trail[i]
                k = 1.0 - (tage / TRAIL_LIFE)
                trail_vecs.append(QVector4D(tx, ty, k * k, 0.0))
            else:
                trail_vecs.append(QVector4D(0.0, 0.0, 0.0, 0.0))
        self._comp_prog.setUniformValueArray("uTrail", trail_vecs)

        click_vecs = []
        for i in range(MAX_CLICKS):
            if i < len(self._clicks):
                cx, cy, cage = self._clicks[i]
                k = cage / CLICK_LIFE
                env = min(1.0, cage / 0.08) * (1.0 - k) * (1.0 - k)
                click_vecs.append(QVector4D(cx, cy, cage, env))
            else:
                click_vecs.append(QVector4D(0.0, 0.0, 0.0, 0.0))
        self._comp_prog.setUniformValueArray("uClicks", click_vecs)

        gl.glDrawArrays(0x0004, 0, 3)  # GL_TRIANGLES
        self._comp_prog.release()
        self._vao.release()

    def cleanup(self) -> None:
        self._timer.stop()
        self.makeCurrent()
        if self._atlas_tex:
            self._atlas_tex.destroy()
            self._atlas_tex = None
        if self._field_fbo:
            self._field_fbo.release()
            self._field_fbo = None
        self.doneCurrent()