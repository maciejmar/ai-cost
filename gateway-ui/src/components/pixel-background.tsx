"use client";

import { useEffect, useRef } from "react";

const PIXEL_SIZE = 4;
type RGB = [number, number, number];

// Warm values from the brief are CMYK percentages, converted to RGB.
const COLOR_STOPS: { position: number; color: RGB }[] = [
  { position: 0, color: [0, 0, 0] },
  { position: 0.5, color: [6, 20, 28] }, // C79 M29 Y0 K89
  { position: 1, color: [9, 29, 41] }, // C78 M29 Y0 K84
];

function sampleGradient(position: number): RGB {
  const upperIndex = COLOR_STOPS.findIndex((stop) => stop.position >= position);
  if (upperIndex <= 0) return COLOR_STOPS[0].color;

  const lower = COLOR_STOPS[upperIndex - 1];
  const upper = COLOR_STOPS[upperIndex] ?? COLOR_STOPS[COLOR_STOPS.length - 1];
  const amount = (position - lower.position) / (upper.position - lower.position);

  return [0, 1, 2].map((channel) =>
    Math.round(lower.color[channel] + (upper.color[channel] - lower.color[channel]) * amount),
  ) as RGB;
}

function pixelNoise(x: number, y: number): number {
  const mixed = Math.imul(x + 1, 374761393) ^ Math.imul(y + 1, 668265263);
  const hashed = Math.imul(mixed ^ (mixed >>> 13), 1274126177);
  return ((hashed ^ (hashed >>> 16)) >>> 0) / 0xffffffff;
}

export function PixelBackground() {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const context = canvas?.getContext("2d");
    if (!canvas || !context) return;

    const draw = () => {
      const columns = Math.ceil(window.innerWidth / PIXEL_SIZE);
      const rows = Math.ceil(window.innerHeight / PIXEL_SIZE);
      canvas.width = columns;
      canvas.height = rows;
      canvas.style.width = `${columns * PIXEL_SIZE}px`;
      canvas.style.height = `${rows * PIXEL_SIZE}px`;

      const image = context.createImageData(columns, rows);
      for (let y = 0; y < rows; y += 1) {
        for (let x = 0; x < columns; x += 1) {
          const pixelOffset = (pixelNoise(x, y) - 0.5) * 4;
          const position = rows > 1 ? Math.max(0, Math.min(1, (y + pixelOffset) / (rows - 1))) : 0;
          const color = sampleGradient(position);
          const index = (y * columns + x) * 4;
          for (let channel = 0; channel < 3; channel += 1) {
            image.data[index + channel] = color[channel];
          }
          image.data[index + 3] = 255;
        }
      }
      context.putImageData(image, 0, 0);
    };

    let resizeFrame = 0;
    const scheduleDraw = () => {
      window.cancelAnimationFrame(resizeFrame);
      resizeFrame = window.requestAnimationFrame(draw);
    };

    draw();
    window.addEventListener("resize", scheduleDraw, { passive: true });
    return () => {
      window.removeEventListener("resize", scheduleDraw);
      window.cancelAnimationFrame(resizeFrame);
    };
  }, []);

  return <canvas aria-hidden="true" className="pixel-background" ref={canvasRef} />;
}
