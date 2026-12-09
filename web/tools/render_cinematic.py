"""Render the command center's original offline artwork, with no network dependency."""

import math
from pathlib import Path

import cv2
import numpy as np

OUT = Path(__file__).resolve().parents[1] / "public" / "cinematic"
OUT.mkdir(parents=True, exist_ok=True)
PALETTES = {
    "core": (73, 156, 255),
    "market": (157, 124, 255),
    "vault": (255, 174, 91),
    "signal": (67, 224, 235),
    "structure": (125, 160, 255),
    "momentum": (255, 162, 100),
    "flow": (66, 209, 201),
    "timing": (176, 123, 255),
    "forecast": (115, 198, 255),
    "validation": (110, 223, 154),
    "execution": (240, 185, 91),
    "research": (164, 143, 234),
}


def render(name, wide=False, phase=0.0):
    w, h = (1440, 620) if wide else (288, 288)
    y, x = np.mgrid[:h, :w].astype(np.float32)
    center_x, center_y = (w * 0.73, h * 0.51) if wide else (w * 0.5, h * 0.5)
    radius = h * (0.225 if wide else 0.251)
    u, v = (x - center_x) / radius, (y - center_y) / radius
    rr = u * u + v * v
    color = np.array(PALETTES[name], dtype=np.float32)
    rgb = np.zeros((h, w, 3), np.float32) + np.array([5, 11, 24], np.float32)
    rgb += np.exp(-rr[..., None] * 0.23) * color * 0.16
    rgb += (
        np.exp(-((u + 1.45) ** 2 + (v - 0.5) ** 2)[..., None] * 0.58)
        * np.array([31, 66, 99], np.float32)
        * 0.23
    )
    grid = np.zeros((h, w, 3), np.uint8)
    if wide:
        rng = np.random.default_rng(71)
        for _ in range(400):
            xx = int(rng.integers(w))
            yy = int(rng.integers(h))
            strength = (0.25 + 0.75 * xx / w) * rng.uniform(0.14, 0.5)
            cv2.circle(
                grid,
                (xx, yy),
                int(rng.integers(1, 3)),
                tuple(float(i * strength) for i in color),
                -1,
                cv2.LINE_AA,
            )
        for i in range(22):
            t = (i - 10) * 0.13
            cv2.line(
                grid,
                (int(center_x + t * radius), int(center_y + radius * 0.73)),
                (int(center_x + t * radius * 24), h),
                (11, 29, 50),
                1,
                cv2.LINE_AA,
            )
        for delta in (1.07, 1.18, 1.38, 1.85, 2.35, 3.1):
            cv2.line(
                grid,
                (0, int(center_y + radius * delta)),
                (w, int(center_y + radius * delta)),
                (12, 31, 55),
                1,
                cv2.LINE_AA,
            )
        for j in range(11):
            xx = int(w * (0.54 + j * 0.040))
            yy = int(h * (0.71 - 0.017 * j + 0.035 * math.cos(j * 1.08)))
            cv2.line(grid, (xx, yy - 14), (xx, yy + 16), (21, 56, 77), 1, cv2.LINE_AA)
            cv2.rectangle(grid, (xx - 3, yy - 3), (xx + 3, yy + 8), (27, 76, 104), -1)
    rgb += grid * 0.8

    layers = [np.zeros((h, w, 3), np.uint8), np.zeros((h, w, 3), np.uint8)]
    for ring in range(4):
        axis = -0.42 + ring * 0.32 + phase * 0.055
        t = np.linspace(0, np.pi * 2, 390)
        size = 1.35 + ring * 0.205
        px = np.cos(t) * size
        py = np.sin(t) * size * (0.28 + 0.045 * ring)
        angle = axis + (0.04 if wide else -0.15)
        xx = (center_x + radius * (px * np.cos(angle) - py * np.sin(angle))).astype(int)
        yy = (center_y + radius * (px * np.sin(angle) + py * np.cos(angle))).astype(int)
        for i in range(1, len(t)):
            if ring in (1, 3) and i % 19 > 12:
                continue
            behind = int(np.sin(t[i]) > 0)
            intensity = (0.39 + ring * 0.08) * (0.45 + 0.55 * (0.5 + 0.5 * np.sin(t[i] + ring)))
            ink = tuple(float(c * intensity) for c in color)
            cv2.line(
                layers[behind],
                (xx[i - 1], yy[i - 1]),
                (xx[i], yy[i]),
                ink,
                1 + (ring == 0),
                cv2.LINE_AA,
            )
        for j in range(ring, 389, 97):
            rradius = 3 if wide else 2
            cv2.circle(
                layers[int(np.sin(t[j]) > 0)],
                (xx[j], yy[j]),
                rradius,
                tuple(map(float, color)),
                -1,
                cv2.LINE_AA,
            )
    rgb += cv2.GaussianBlur(layers[0], (0, 0), 7) * 0.67 + layers[0]

    inside = rr < 1
    z = np.sqrt(np.maximum(0, 1 - rr))
    longitude = np.arctan2(u, z) + phase * 0.05
    latitude = np.arcsin(np.clip(v, -1, 1))
    rim = (1 - z) ** 2.4
    key = np.clip(-0.37 * u - 0.46 * v + 0.62 * z, 0, 1)
    reflection = np.exp(-((u + 0.38 + 0.12 * v) ** 2 / 0.024 + (v + 0.52) ** 2 / 0.17)) * z
    upper = np.exp(-((v + 0.52 - 0.14 * u) ** 2) / 0.029) * (0.35 + 0.65 * z)
    grain = 0.35 + 0.65 * np.cos(90 * latitude + 16 * longitude) ** 2
    sphere = np.zeros_like(rgb) + np.array([6, 14, 31], np.float32)
    sphere += (key**2 * 0.29 + rim * 0.57 + reflection * 0.85 + upper * 0.28)[..., None] * color
    sphere += (reflection * 0.34 + upper * 0.25)[..., None] * np.array([105, 139, 173], np.float32)
    sphere += grain[..., None] * 2.6
    seam = ((np.cos(18 * longitude) > 0.984) | (np.cos(22 * latitude) > 0.986)) & (z > 0.4)
    sphere[seam] *= 0.7
    line = v + 0.08 + 0.11 * u
    visor = (abs(line) < 0.135 * np.sqrt(np.maximum(0, 1 - (u / 0.94) ** 2))) & (abs(u) < 0.94)
    sphere[visor] = sphere[visor] * 0.25 + color * 0.035
    gleam = np.exp(-((line / 0.025) ** 2)) * np.clip(1 - abs(u) * 1.03, 0, 1) * visor
    sphere += gleam[..., None] * color * 1.15
    for off in (-0.35, 0.35):
        lamp = np.exp(-((u - off) ** 2 / 0.006 + line**2 / 0.0016)) * visor
        sphere += lamp[..., None] * np.array([187, 218, 255], np.float32) * 0.82
    badge = (abs(v - 0.4) < 0.018) & (abs(u) < 0.19)
    sphere[badge] += color * 0.42
    rgb[inside] = sphere[inside]
    glow = cv2.GaussianBlur(layers[1], (0, 0), 5) * 0.83
    rgb += glow + layers[1] * 0.86
    if wide:
        vignette = np.clip(
            1 - ((x - w * 0.58) / (w * 0.85)) ** 2 * 0.3 - ((y - h * 0.5) / h) ** 2 * 0.3, 0.5, 1
        )
        rgb *= vignette[..., None]
    return cv2.cvtColor(np.clip(rgb, 0, 255).astype(np.uint8), cv2.COLOR_RGB2BGR)


for name in PALETTES:
    cv2.imwrite(
        str(OUT / (name + ".webp")),
        render(name, name in ("core", "market", "vault")),
        [cv2.IMWRITE_WEBP_QUALITY, 86],
    )

# Render a short silent orbital loop. Core WebP is the static fallback.
video = cv2.VideoWriter(
    str(OUT / "core-orbit.webm"), cv2.VideoWriter_fourcc(*"VP80"), 15, (720, 310)
)
if video.isOpened():
    for i in range(45):
        phase = math.sin(i * 2 * math.pi / 45)
        video.write(
            cv2.resize(render("core", True, phase), (720, 310), interpolation=cv2.INTER_AREA)
        )
    video.release()
