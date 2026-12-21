"use strict";

function drawQr(canvas, link) {
    const generator = window.qrcode;
    generator.stringToBytes = generator.stringToBytesFuncs["UTF-8"];
    const qr = generator(0, "M");
    qr.addData(link);
    qr.make();
    const modules = qr.getModuleCount();
    const quiet = 4;
    const scale = 6;
    canvas.width = canvas.height = (modules + quiet * 2) * scale;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#000";
    for (let row = 0; row < modules; row++) {
      for (let col = 0; col < modules; col++) {
        if (qr.isDark(row, col)) ctx.fillRect((col + quiet) * scale, (row + quiet) * scale, scale, scale);
      }
    }
}
