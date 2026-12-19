// Bespoke SVG Studio Mascots for Majelis Muse Studio
// Built strictly via createElementNS (zero markup strings).

const NS = "http://www.w3.org/2000/svg";

export const MASCOT_CATALOG = [
    { id: "cat", label: "Kucing" },
    { id: "fox", label: "Rubah" },
    { id: "owl", label: "Hantu" },
    { id: "bot", label: "Robot" },
    { id: "bear", label: "Beruang" },
    { id: "bunny", label: "Kelinci" },
    { id: "panda", label: "Panda" },
    { id: "dog", label: "Anjing" },
    { id: "frog", label: "Katak" },
    { id: "dragon", label: "Naga" },
];

function svgEl(tag, attrs = {}) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
}

function addEars(g, style, color) {
    if (style === "cat") {
        g.append(
            svgEl("polygon", { points: "16,28 21,11 32,22", fill: color }),
            svgEl("polygon", { points: "48,28 43,11 32,22", fill: color }),
            svgEl("polygon", { points: "19,25 22,16 28,22", fill: "#ffd6cc", opacity: "0.75" }),
            svgEl("polygon", { points: "45,25 42,16 36,22", fill: "#ffd6cc", opacity: "0.75" }),
        );
    } else if (style === "fox") {
        g.append(
            svgEl("polygon", { points: "13,29 17,8 31,21", fill: color }),
            svgEl("polygon", { points: "51,29 47,8 33,21", fill: color }),
            svgEl("polygon", { points: "17,25 19,14 27,21", fill: "#fff3e6" }),
            svgEl("polygon", { points: "47,25 45,14 37,21", fill: "#fff3e6" }),
        );
    } else if (style === "bear") {
        g.append(
            svgEl("circle", { cx: 18, cy: 19, r: 8, fill: color }),
            svgEl("circle", { cx: 46, cy: 19, r: 8, fill: color }),
            svgEl("circle", { cx: 18, cy: 19, r: 4, fill: "#ffdcc8", opacity: "0.8" }),
            svgEl("circle", { cx: 46, cy: 19, r: 4, fill: "#ffdcc8", opacity: "0.8" }),
        );
    } else if (style === "bunny") {
        g.append(
            svgEl("rect", { x: 18, y: 4, width: 9, height: 24, rx: 4.5, fill: color }),
            svgEl("rect", { x: 37, y: 4, width: 9, height: 24, rx: 4.5, fill: color }),
            svgEl("rect", { x: 20.5, y: 8, width: 4, height: 15, rx: 2, fill: "#ffd6dc" }),
            svgEl("rect", { x: 39.5, y: 8, width: 4, height: 15, rx: 2, fill: "#ffd6dc" }),
        );
    } else if (style === "bot") {
        g.append(
            svgEl("line", { x1: 32, y1: 18, x2: 32, y2: 8, stroke: color, "stroke-width": 3, "stroke-linecap": "round" }),
            svgEl("circle", { cx: 32, cy: 7, r: 4, fill: "#fbbf24" }),
        );
    } else if (style === "panda" || style === "dog") {
        g.append(
            svgEl("circle", { cx: 17, cy: 18, r: 8, fill: color }),
            svgEl("circle", { cx: 47, cy: 18, r: 8, fill: color }),
        );
    } else if (style === "frog") {
        g.append(
            svgEl("circle", { cx: 20, cy: 14, r: 6, fill: color }),
            svgEl("circle", { cx: 44, cy: 14, r: 6, fill: color }),
        );
    } else if (style === "dragon") {
        g.append(
            svgEl("polygon", { points: "14,26 8,8 26,18", fill: color }),
            svgEl("polygon", { points: "50,26 56,8 38,18", fill: color }),
        );
    } else if (style === "owl") {
        g.append(
            svgEl("polygon", { points: "17,24 14,12 27,19", fill: color }),
            svgEl("polygon", { points: "47,24 50,12 37,19", fill: color }),
        );
    }
}

function addFace(g, style, state) {
    // Cheek highlights / snout
    if (style === "fox" || style === "bear") {
        g.append(svgEl("ellipse", { cx: 32, cy: 40, rx: 11, ry: 7.5, fill: "#fff7ee", opacity: "0.92" }));
    }
    if (style === "owl") {
        g.append(
            svgEl("circle", { cx: 24, cy: 33, r: 7, fill: "#fff9f0", stroke: "#2d3142", "stroke-width": 1.6 }),
            svgEl("circle", { cx: 40, cy: 33, r: 7, fill: "#fff9f0", stroke: "#2d3142", "stroke-width": 1.6 }),
            svgEl("line", { x1: 31, y1: 33, x2: 33, y2: 33, stroke: "#2d3142", "stroke-width": 1.6 }),
        );
    }
    if (style === "bot") {
        g.append(svgEl("rect", { x: 17, y: 27, width: 30, height: 14, rx: 7, fill: "#1e2436" }));
    }

    const eyeColor = style === "bot" ? "#7dd3fc" : "#1f2433";
    if (state === "sleeping") {
        g.append(
            svgEl("path", { d: "M20 34 Q24 37 28 34", fill: "none", stroke: eyeColor, "stroke-width": 2.2, "stroke-linecap": "round" }),
            svgEl("path", { d: "M36 34 Q40 37 44 34", fill: "none", stroke: eyeColor, "stroke-width": 2.2, "stroke-linecap": "round" }),
        );
    } else if (state === "error") {
        g.append(
            svgEl("path", { d: "M21 31 L27 37 M27 31 L21 37", stroke: "#ef4444", "stroke-width": 2.2, "stroke-linecap": "round" }),
            svgEl("path", { d: "M37 31 L43 37 M43 31 L37 37", stroke: "#ef4444", "stroke-width": 2.2, "stroke-linecap": "round" }),
        );
    } else if (state === "typing") {
        g.append(
            svgEl("path", { d: "M20 34 Q24 30 28 34", fill: "none", stroke: eyeColor, "stroke-width": 2.4, "stroke-linecap": "round" }),
            svgEl("path", { d: "M36 34 Q40 30 44 34", fill: "none", stroke: eyeColor, "stroke-width": 2.4, "stroke-linecap": "round" }),
        );
    } else {
        const cy = state === "thinking" ? 31.5 : 33.5;
        g.append(
            svgEl("circle", { cx: 24, cy, r: 3.1, fill: eyeColor }),
            svgEl("circle", { cx: 40, cy, r: 3.1, fill: eyeColor }),
            svgEl("circle", { cx: 25, cy: cy - 1, r: 1.1, fill: "#ffffff" }),
            svgEl("circle", { cx: 41, cy: cy - 1, r: 1.1, fill: "#ffffff" }),
        );
    }

    // Blush & mouth/beak
    if (style !== "bot") {
        g.append(
            svgEl("ellipse", { cx: 17.5, cy: 38.5, rx: 3, ry: 1.8, fill: "#ff9b9b", opacity: "0.55" }),
            svgEl("ellipse", { cx: 46.5, cy: 38.5, rx: 3, ry: 1.8, fill: "#ff9b9b", opacity: "0.55" }),
        );
    }
    if (style === "owl") {
        g.append(svgEl("polygon", { points: "30,37 34,37 32,42", fill: "#f59e0b" }));
    } else if (style !== "bot") {
        g.append(svgEl("path", { d: "M29 40 Q32 43 35 40", fill: "none", stroke: "#2b2f3d", "stroke-width": 1.8, "stroke-linecap": "round" }));
    }
}

export function createMascotSVG(style = "cat", color = "#e06d53", state = "idle", size = 56) {
    const svg = svgEl("svg", {
        viewBox: "0 0 64 64",
        width: size,
        height: size,
        class: `mascot-svg state-${state}`,
        "aria-hidden": "true",
    });

    const g = svgEl("g", { class: "mascot-head" });
    addEars(g, style, color);
    if (style === "bot") {
        g.append(svgEl("rect", { x: 13, y: 18, width: 38, height: 32, rx: 12, fill: color }));
    } else {
        g.append(svgEl("ellipse", { cx: 32, cy: 35, rx: 20, ry: 17.5, fill: color }));
    }
    addFace(g, style, state);
    svg.append(g);

    // Cute mini paws resting on desk edge
    const paws = svgEl("g", { class: "mascot-paws" });
    paws.append(
        svgEl("ellipse", { cx: 21, cy: 55, rx: 5.5, ry: 3.8, fill: color }),
        svgEl("ellipse", { cx: 43, cy: 55, rx: 5.5, ry: 3.8, fill: color }),
    );
    svg.append(paws);

    return svg;
}
