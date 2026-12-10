/* "You Deserve Your Dreams" poster, drawn as editable vectors (1000 x 1000 pt, RGB).
 * Run it in Illustrator (File > Scripts > Other Script...) or through the MCP bridge.
 * Coordinates below are y-down from the artboard's top-left; P() converts them. */
(function () {
    var W = 1000, H = 1000;
    var doc = app.documents.add(DocumentColorSpace.RGB, W, H);
    var C = {
        lilac: "#C7A3DE", grid: "#9B78C2", red: "#E8452C", orange: "#F28A2A", green: "#1E8A4A",
        purple: "#5A3C9C", cream: "#F4E4C4", ink: "#1A1416", pink: "#E9A3C9"
    };
    function rgb(hex) {
        var c = new RGBColor();
        c.red = parseInt(hex.substr(1, 2), 16); c.green = parseInt(hex.substr(3, 2), 16); c.blue = parseInt(hex.substr(5, 2), 16);
        return c;
    }
    var AB = doc.artboards[0].artboardRect;  // [left, top, right, bottom]; the origin varies by version
    function P(x, y) { return [AB[0] + x, AB[1] - y]; }
    function layer(name) { var l = doc.layers.add(); l.name = name; return l; }
    function style(item, fill, stroke, width) {
        if (fill) { item.filled = true; item.fillColor = rgb(fill); } else item.filled = false;
        if (stroke) { item.stroked = true; item.strokeColor = rgb(stroke); item.strokeWidth = width || 4; item.strokeJoin = StrokeJoin.ROUNDENDJOIN; item.strokeCap = StrokeCap.ROUNDENDCAP; }
        else item.stroked = false;
        return item;
    }
    /* Smooth closed path through points (Catmull-Rom converted to Bezier handles). */
    function blob(parent, pts, fill, stroke, width, name) {
        var p = parent.pathItems.add(), n = pts.length, i;
        p.closed = true;
        for (i = 0; i < n; i++) {
            var a = pts[(i - 1 + n) % n], b = pts[i], c = pts[(i + 1) % n];
            var dx = (c[0] - a[0]) / 6, dy = (c[1] - a[1]) / 6;
            var pt = p.pathPoints.add();
            pt.anchor = P(b[0], b[1]);
            pt.leftDirection = P(b[0] - dx, b[1] - dy);
            pt.rightDirection = P(b[0] + dx, b[1] + dy);
        }
        if (name) p.name = name;
        return style(p, fill, stroke, width);
    }
    function poly(parent, pts, fill, stroke, width, name) {
        var p = parent.pathItems.add(), arr = [];
        for (var i = 0; i < pts.length; i++) arr.push(P(pts[i][0], pts[i][1]));
        p.setEntirePath(arr); p.closed = true;
        if (name) p.name = name;
        return style(p, fill, stroke, width);
    }
    function ellipse(parent, cx, cy, rx, ry, fill, stroke, width) {
        var tl = P(cx - rx, cy - ry);
        return style(parent.pathItems.ellipse(tl[1], tl[0], rx * 2, ry * 2), fill, stroke, width);
    }
    /* Half ring between radii r1 < r2, opening downward (up = true) or upward. */
    function arcBand(parent, cx, cy, r1, r2, up, fill) {
        var pts = [], steps = 48, i, s = up ? -1 : 1;
        for (i = 0; i <= steps; i++) { var t = Math.PI * i / steps; pts.push([cx - r2 * Math.cos(t), cy + s * r2 * Math.sin(t)]); }
        for (i = steps; i >= 0; i--) { var u = Math.PI * i / steps; pts.push([cx - r1 * Math.cos(u), cy + s * r1 * Math.sin(u)]); }
        return poly(parent, pts, fill, C.ink, 3.5);
    }
    function rainbow(parent, cx, cy, up) {
        var g = parent.groupItems.add(), bands = [[150, 178, C.green], [122, 150, C.orange], [94, 122, C.red], [72, 94, C.cream]];
        for (var i = 0; i < bands.length; i++) arcBand(g, cx, cy, bands[i][0], bands[i][1], up, bands[i][2]);
        return g;
    }
    /* Cloud: stroked circles first, then the same circles filled on top, so only the outer outline shows. */
    function cloud(parent, cx, cy, s) {
        var g = parent.groupItems.add(), parts = [[-46, 6, 30], [-14, -14, 38], [26, -8, 34], [52, 12, 24], [0, 14, 40]], i;
        for (i = 0; i < parts.length; i++) ellipse(g, cx + parts[i][0] * s, cy + parts[i][1] * s, parts[i][2] * s, parts[i][2] * s * 0.82, null, C.ink, 7);
        for (i = 0; i < parts.length; i++) ellipse(g, cx + parts[i][0] * s, cy + parts[i][1] * s, parts[i][2] * s, parts[i][2] * s * 0.82, C.cream, null);
        return g;
    }
    function heart(parent, cx, cy, size, fill, outline, rot) {
        var pts = [];
        for (var i = 0; i < 64; i++) {
            var t = 2 * Math.PI * i / 64, x = 16 * Math.pow(Math.sin(t), 3),
                y = 13 * Math.cos(t) - 5 * Math.cos(2 * t) - 2 * Math.cos(3 * t) - Math.cos(4 * t);
            pts.push([cx + x * size / 16, cy - y * size / 16]);
        }
        var h = poly(parent, pts, fill, outline, 10);
        if (rot) h.rotate(rot);
        return h;
    }
    function sparkle(parent, cx, cy, r, fill) {
        var p = parent.pathItems.add(), k = r * 0.18, pts = [[0, -r], [k, -k], [r, 0], [k, k], [0, r], [-k, k], [-r, 0], [-k, -k]], arr = [];
        for (var i = 0; i < pts.length; i++) arr.push(P(cx + pts[i][0], cy + pts[i][1]));
        p.setEntirePath(arr); p.closed = true;
        return style(p, fill, C.ink, 2.5);
    }
    function dots(parent, x, y, n, m, gap, r) {
        for (var i = 0; i < n; i++) for (var j = 0; j < m; j++) ellipse(parent, x + i * gap, y + j * gap, r, r, C.ink, null);
    }

    var bg = layer("background"), deco = layer("corners"), mid = layer("rainbows"), front = layer("center"), det = layer("details");
    doc.layers.getByName("Layer 1").remove();

    /* Background and grid */
    poly(bg, [[0, 0], [W, 0], [W, H], [0, H]], C.lilac, null, 0, "paper");
    var grid = bg.groupItems.add(); grid.name = "grid";
    for (var g = 40; g < W; g += 52) {
        style(grid.pathItems.add(), null, C.grid, 2).setEntirePath([P(g, 0), P(g, H)]);
        style(grid.pathItems.add(), null, C.grid, 2).setEntirePath([P(0, g), P(W, g)]);
    }

    /* Corner blobs */
    blob(deco, [[-40, -40], [300, -40], [330, 60], [250, 150], [150, 170], [80, 260], [-40, 300]], C.red, null, 0, "tl_red");
    blob(deco, [[640, -40], [1040, -40], [1040, 330], [930, 300], [860, 210], [760, 190], [700, 110]], C.cream, null, 0, "tr_cream");
    blob(deco, [[860, -40], [1040, -40], [1040, 230], [960, 200], [900, 130], [840, 60]], C.purple, null, 0, "tr_purple");
    blob(deco, [[-40, 640], [70, 600], [180, 640], [230, 750], [330, 830], [360, 1040], [-40, 1040]], C.orange, null, 0, "bl_orange");
    blob(deco, [[-40, 780], [60, 760], [140, 830], [170, 940], [210, 1040], [-40, 1040]], C.green, null, 0, "bl_green");
    blob(deco, [[-40, 900], [40, 890], [90, 960], [100, 1040], [-40, 1040]], C.purple, null, 0, "bl_purple");
    blob(deco, [[700, 1040], [740, 930], [850, 860], [940, 760], [1040, 720], [1040, 1040]], C.cream, null, 0, "br_cream");
    blob(deco, [[860, 1040], [900, 960], [980, 920], [1040, 900], [1040, 1040]], C.purple, null, 0, "br_purple");
    dots(deco, 905, 40, 3, 1, 26, 6);

    /* Rainbows with clouds */
    rainbow(mid, 500, 260, true).name = "rainbow_top";
    rainbow(mid, 500, 770, false).name = "rainbow_bottom";

    /* Starburst */
    var bc = P(500, 505), burst = front.pathItems.star(bc[0], bc[1], 330, 268, 22);
    style(burst, C.red, C.ink, 5); burst.name = "burst"; burst.rotate(4);
    cloud(front, 345, 255, 1.05).name = "cloud_tl";
    cloud(front, 650, 255, 1.0).name = "cloud_tr";
    cloud(front, 345, 765, 1.0).name = "cloud_bl";
    cloud(front, 655, 765, 1.05).name = "cloud_br";

    /* Headline */
    var lines = ["YOU", "DESERVE", "YOUR", "DREAMS"], words = front.groupItems.add(); words.name = "headline";
    for (var i = 0; i < lines.length; i++) {
        var t = words.textFrames.add();
        t.contents = lines[i];
        var a = t.textRange.characterAttributes;
        var fonts = ["AcuminConcept-UltraBlack", "Arial-Black"];
        for (var f = 0; f < fonts.length; f++) { try { a.textFont = app.textFonts.getByName(fonts[f]); break; } catch (e) {} }
        a.size = 88; a.fillColor = rgb(C.ink); a.tracking = 10;
        t.paragraphs[0].paragraphAttributes.justification = Justification.CENTER;
        t.position = P(475 - t.width / 2, 345 + i * 80);
    }
    words.rotate(-8);

    /* Pencil */
    var pencil = det.groupItems.add(); pencil.name = "pencil";
    poly(pencil, [[0, 0], [190, 0], [190, 52], [0, 52]], C.green, C.ink, 4);
    poly(pencil, [[0, 17], [190, 17], [190, 35], [0, 35]], C.orange, C.ink, 3);
    poly(pencil, [[190, 0], [225, 0], [225, 52], [190, 52]], C.cream, C.ink, 4);
    poly(pencil, [[0, 0], [-62, 26], [0, 52]], C.cream, C.ink, 4);
    poly(pencil, [[-40, 17], [-62, 26], [-40, 35]], C.ink, C.ink, 2);
    pencil.resize(80, 80);
    pencil.rotate(32);
    pencil.position = P(655, 350);

    /* Hearts, triangles, sparkles, dots */
    heart(det, 85, 360, 58, C.purple, C.cream, 10).name = "heart_purple";
    heart(det, 90, 880, 56, C.red, C.cream, -8).name = "heart_red";
    poly(det, [[785, 800], [895, 760], [850, 900]], C.green, C.ink, 3).name = "tri_green";
    poly(det, [[745, 860], [880, 870], [800, 940]], C.red, C.ink, 3).name = "tri_red";
    var sp = [[60, 75, 26, C.orange], [180, 150, 18, C.cream], [140, 560, 20, C.cream], [70, 650, 14, C.green],
              [610, 25, 18, C.cream], [960, 480, 14, C.purple], [905, 670, 22, C.cream], [245, 735, 22, C.green],
              [905, 560, 10, C.cream], [470, 960, 12, C.cream], [960, 420, 9, C.cream]];
    for (var s = 0; s < sp.length; s++) sparkle(det, sp[s][0], sp[s][1], sp[s][2], sp[s][3]);
    dots(det, 40, 560, 3, 3, 24, 5);
    dots(det, 930, 600, 2, 3, 24, 5);

    app.redraw();
    return doc.name;
})();
