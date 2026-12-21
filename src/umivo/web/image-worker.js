"use strict";

// Shared encoder for the background queue and browsers without OffscreenCanvas.
async function encodeAttachment(file, budget, image, canvas, w, h) {
    const type = file.type || file.mime, long = Math.max(w, h);
    const edge = long * 2160 === Math.min(w, h) * 4096 ? 4096 : 3840;
    const keep = long <= edge && file.size <= budget;
    // Leave small originals and possible animations alone unless a pixel or transport limit intervenes.
    if (keep && (file.size <= 400000 || type === "image/gif" || type === "image/webp")) return file;
    const encode = async (mime, quality) => {
      const copy = canvas.convertToBlob
        ? await canvas.convertToBlob({type: mime, quality})
        : await new Promise(resolve => canvas.toBlob(resolve, mime, quality));
      if (!copy) throw new Error("Could not resize this image");
      return copy;
    };
    let scale = Math.min(1, edge / long), mime = "image/jpeg";
    const ctx = canvas.getContext("2d");
    for (let i = 0; i < 8; i++) {
      canvas.width = Math.max(1, Math.round(w * scale));
      canvas.height = Math.max(1, Math.round(h * scale));
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      if (!i && type !== "image/jpeg") {
        // Keep text and line art lossless whenever they fit. Never flatten transparency onto black.
        const png = await encode("image/png");
        if (keep && file.size <= png.size) return file;
        if (png.size <= budget) return png;
        const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
        for (let a = 3; a < pixels.length; a += 4) {
          if (pixels[a] !== 255) { mime = "image/webp"; break; }
        }
      }
      let copy;
      for (const quality of i ? [0.8, 0.72, 0.62] : [0.92, 0.87, 0.8, 0.72, 0.62, 0.55]) {
        copy = await encode(mime, quality);
        if (keep && copy.size > file.size * 0.9) return file;
        if (copy.size <= budget) return copy;
        if (copy.type !== mime) break;  // canvas fell back to PNG
      }
      scale *= Math.min(0.9, Math.sqrt(budget / copy.size) * 0.96);
    }
    throw new Error("Too large after resizing");
}

if (typeof document === "undefined") {
  self.onmessage = async ({data: {file, budget}}) => {
    let image;
    try {
      image = await createImageBitmap(file);
      const blob = await encodeAttachment(file, budget, image, new OffscreenCanvas(1, 1), image.width, image.height);
      self.postMessage(blob);
    } catch {
      self.postMessage(null); // retry with the browser's native image decoder
    } finally {
      image?.close();
    }
  };
}
