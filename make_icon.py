from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw


def generate_trackfix_icon(out_dir: Path) -> tuple[Path, Path]:
    """生成高分辨率 1024px PNG 与多尺寸 Windows .ico 图标。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    size = 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 1. 创建渐变底图（深蓝 -> 靛紫 -> 右下微粉）
    grad = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    px = grad.load()
    for y in range(size):
        ty = y / (size - 1)
        for x in range(size):
            tx = x / (size - 1)
            t = 0.55 * tx + 0.45 * ty
            if t < 0.65:
                u = t / 0.65
                r = int(29 + (79 - 29) * u)
                g = int(78 + (70 - 78) * u)
                b = int(216 + (229 - 216) * u)
            else:
                u = (t - 0.65) / 0.35
                r = int(79 + (244 - 79) * u)
                g = int(70 + (100 - 70) * u)
                b = int(229 + (153 - 229) * u)
            px[x, y] = (r, g, b, 255)

    # 2. 圆角矩形蒙版（现代 Windows 11 / macOS 风格圆角）
    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    pad = 48
    mdraw.rounded_rectangle([pad, pad, size - pad, size - pad], radius=210, fill=255)
    img.paste(grad, (0, 0), mask)

    draw = ImageDraw.Draw(img)

    # 3. 微妙内高光边框
    draw.rounded_rectangle(
        [pad + 6, pad + 6, size - pad - 6, size - pad - 6],
        radius=204,
        outline=(255, 255, 255, 55),
        width=8,
    )

    # 4. 背景轻柔音波条（左侧装饰）
    bars = [
        (210, 460, 560),
        (270, 380, 640),
        (330, 420, 600),
    ]
    for bx, top, bottom in bars:
        draw.rounded_rectangle([bx, top, bx + 34, bottom], radius=17, fill=(255, 255, 255, 115))

    # 5. 主视觉：粗线条双音符（清晰辨识，缩到 16px 依然锐利）
    white = (255, 255, 255, 255)
    # 音符符干 + 顶部横梁
    draw.polygon(
        [(460, 275), (755, 220), (755, 315), (460, 370)],
        fill=white,
    )
    draw.rounded_rectangle([460, 275, 526, 650], radius=20, fill=white)
    draw.rounded_rectangle([689, 225, 755, 585], radius=20, fill=white)

    # 两个圆润音符头
    draw.ellipse([352, 578, 526, 722], fill=white)
    draw.ellipse([580, 518, 755, 662], fill=white)

    # 6. 右下角“修复完成”绿色徽章（象征 TrackFix 修复完成）
    cx, cy, cr = 768, 768, 136
    # 外圈深色描边分隔
    draw.ellipse([cx - cr - 18, cy - cr - 18, cx + cr + 18, cy + cr + 18], fill=(15, 23, 42, 160))
    draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=(16, 185, 129, 255))
    # 粗白色对勾
    draw.line(
        [(cx - 58, cy + 4), (cx - 14, cy + 48), (cx + 64, cy - 42)],
        fill=white,
        width=32,
        joint="curve",
    )
    # 端点圆角补齐
    for px_pt, py_pt in [(cx - 58, cy + 4), (cx - 14, cy + 48), (cx + 64, cy - 42)]:
        draw.ellipse([px_pt - 16, py_pt - 16, px_pt + 16, py_pt + 16], fill=white)

    png_path = out_dir / "trackfix.png"
    ico_path = out_dir / "trackfix.ico"
    img.save(png_path, format="PNG")

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(ico_path, format="ICO", sizes=ico_sizes)
    return png_path, ico_path


if __name__ == "__main__":
    p, i = generate_trackfix_icon(Path(__file__).resolve().parent / "assets")
    print("Generated:", p, i)
