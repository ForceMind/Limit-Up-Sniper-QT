'生成应用图标 — 白色 squircle 背景 + 紫色 Logo'
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT_ICO = Path(__file__).parent / "icon.ico"
OUT_ICNS = Path(__file__).parent / "icon.icns"

# 背景: 白色 squircle (不透明, macOS 规范)
BG = (255, 255, 255, 255)
# logo 线条色: 紫色 #5B21B6 (与 Logo.tsx / favicon.svg 一致)
LOGO = (91, 33, 182, 255)       # #5B21B6
# wick 影线: 同色不透明 (半透明在小尺寸会糊掉)
LOGO_WICK = (91, 33, 182, 255)


def _draw(size: int, sw_b: float, sw_w: float, body_w: float) -> Image.Image:
    """绘制单尺寸图标 (像素直接映射 32-viewBox)。"""
    factor = max(8, 2048 // size)
    s = size * factor
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)


    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.22), fill=BG)

    def p(v):
        return v * s / 32

    swb = max(1, int(round(sw_b * factor)))
    sww = max(1, int(round(sw_w * factor)))

    # 方括号 [ ]
    for pts in [[(10, 4), (4, 4), (4, 28), (10, 28)], [(22, 4), (28, 4), (28, 28), (22, 28)]]:
        scaled = [(p(x), p(y)) for x, y in pts]
        for i in range(len(scaled) - 1):
            d.line([scaled[i], scaled[i + 1]], fill=LOGO, width=swb, joint="curve")

    # wick 影线 (上短下长)
    d.line([(p(16), p(7)), (p(16), p(25))], fill=LOGO_WICK, width=sww)
    wcap = sww // 2 + 1
    for cy in [7, 25]:
        d.ellipse([p(16) - wcap, p(cy) - wcap, p(16) + wcap, p(cy) + wcap], fill=LOGO_WICK)

    # body 实体 (偏上 → 上影短下影长)
    d.rounded_rectangle(
        [p(16 - body_w / 2), p(9), p(16 + body_w / 2), p(19)],
        radius=p(0.5), fill=LOGO,
    )

    return img.resize((size, size), Image.LANCZOS)


def draw_logo(size: int) -> Image.Image:
    '按尺寸选参数, 保证各尺寸视觉粗细一致'
    if size <= 16:
        return _draw(size, sw_b=4.5, sw_w=3.8, body_w=9)
    elif size <= 32:
        return _draw(size, sw_b=4.2, sw_w=3.6, body_w=8)
    else:
        # ≥48px 统一用基准 4.0, 不随尺寸递减
        return _draw(size, sw_b=4.0, sw_w=3.4, body_w=8)


def _save_ico(images_by_size: dict[int, Image.Image]) -> None:
    """Windows .ico (16/32/48/64/128/256)。主图 256 优先, 资源管理器大图清晰。"""
    sizes = [16, 32, 48, 64, 128, 256]
    images = [images_by_size[s] for s in sizes]
    images[-1].save(
        OUT_ICO, format="ICO",
        sizes=[(s, s) for s in sizes],
        append_images=images[:-1],
    )
    print(f"生成: {OUT_ICO} (尺寸 {sizes})")


def _save_icns(images_by_size: dict[int, Image.Image]) -> None:
    'macOS .icns (16/32/64/128/256/512)'
    sizes = [16, 32, 64, 128, 256, 512]
    images = [images_by_size[s] for s in sizes]
    images[-1].save(
        OUT_ICNS, format="ICNS",
        append_images=images[:-1],
    )
    print(f"生成: {OUT_ICNS} (尺寸 {sizes})")


def main() -> None:
    # 一次绘制所有用到的尺寸 (ico 和 icns 取并集), 避免重复绘制
    all_sizes = {16, 32, 48, 64, 128, 256, 512}
    images_by_size = {sz: draw_logo(sz) for sz in all_sizes}
    _save_ico(images_by_size)
    _save_icns(images_by_size)


if __name__ == "__main__":
    main()
