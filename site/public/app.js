const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
const make = (tag, props = {}, ...kids) => { const el = Object.assign(document.createElement(tag), props); el.append(...kids); return el; };
const { gallery, checks, transcript, frames } = window.DATA;

// The tools. Same weights and same word matching as src/resourceful/search.py.
const { objects, tools } = window.TOOLS;
const IGNORED = new Set("a an and any for from get i in is it me my need of on or the to want with find show please can you use using tool mcp server all what how this that do".split(" "));
const VAGUE = new Set("make create control manage work look edit read write open check run add search list website file data app page".split(" "));
const SAME = { picture: "image", photo: "image", pic: "image", docs: "documentation", doc: "documentation", movie: "video", clip: "video", db: "database", postgres: "postgresql", spreadsheet: "excel", xlsx: "excel", docx: "word", webpage: "page", k8s: "kubernetes", repo: "repository", ticket: "issue", diagrams: "diagram", mail: "email", graph: "chart", plot: "chart", forecast: "weather", stock: "stocks", accessible: "accessibility", a11y: "accessibility", songs: "music", song: "music" };
const terms = text => new Set((text.toLowerCase().match(/[a-z0-9]+/g) ?? []).filter(w => !IGNORED.has(w)).map(w => {
  w = SAME[w] ?? w;
  if (w.length > 3 && w.endsWith("s") && !w.endsWith("ss")) w = w.slice(0, -1);
  return SAME[w] ?? w;
}));
const seenIn = new Map();
for (const t of tools) {
  const ours = t.group === "Built in";
  t.weights = new Map();
  for (const [weight, text] of ours ? [[4, t.name.replaceAll("_", " ")], [3, t.more], [1.5, t.about], [1.5, t.also]] : [[4, t.name.replace(/mcp|server/g, " ")], [3, t.about], [1, t.group], [.8, t.also]])
    for (const w of terms(text)) t.weights.set(w, Math.max(t.weights.get(w) ?? 0, weight * (ours ? 2.2 : 1)));
  for (const w of t.weights.keys()) seenIn.set(w, (seenIn.get(w) ?? 0) + 1);
}
const match = query => {
  const asked = [...terms(query)], scored = tools.map(t => {
    const hits = asked.filter(w => t.weights.has(w));
    return [hits.reduce((s, w) => s + t.weights.get(w) * Math.log(1 + tools.length / seenIn.get(w)) * (VAGUE.has(w) ? .4 : 1), 0) * hits.length / asked.length, t];
  }).filter(([s]) => s).sort((a, b) => b[0] - a[0] || (a[1].name < b[1].name ? -1 : 1));
  return scored.filter(([s]) => s >= scored[0][0] * .25).slice(0, 5).map(([, t]) => t);
};
const PICTURES = [[/video|youtube/, "reel"], [/image|icon/, "camera"], [/document/, "page"], [/brand|app_store/, "shop"], [/page|site|web/, "glass"]];
const picture = t => t.group === "Built in" ? PICTURES.find(([p]) => p.test(t.name))?.[1] ?? "key" : objects[t.group];
const found = $("#found"), count = $("#count"), more = $("#more"), ask = $("#ask");
let group = "Built in", everything = false;
const draw = () => {
  const query = ask.q.value.trim(), matching = query ? match(query) : tools.filter(t => t.group === group), few = innerWidth < 600 ? 5 : 9;
  const shown = query || everything ? matching : matching.slice(0, few);
  $$("#groups button").forEach(b => b.setAttribute("aria-pressed", !query && b.dataset.group === group));
  count.textContent = query ? (matching.length ? "What your agent would see" : "Nothing for that. Try other words, or suggest a tool on GitHub.") : `${group}, ${matching.length} tools`;
  more.hidden = shown.length === matching.length;
  more.textContent = `Show all ${matching.length}`;
  found.replaceChildren(...shown.map(t => {
    const name = t.source ? make("b", {}, make("a", { href: t.source, textContent: t.name })) : make("b", { textContent: t.name });
    const from = t.source ? `Borrowed${t.by ? ` from ${t.by}` : ""}` : "Built in";
    return make("li", {}, make("img", { src: `/objects/${picture(t)}.svg`, alt: "", width: 104, height: 104 }), make("div", {}, name, make("p", { textContent: t.about }), make("small", { textContent: from })));
  }));
};
const pick = name => { group = name; everything = false; ask.q.value = ""; draw(); };
$("#groups").append(...Object.entries(objects).map(([name, object]) => {
  const button = make("button", { type: "button", onclick: () => pick(name) }, make("img", { src: `/objects/${object}.svg`, alt: "", width: 44, height: 44 }), name, make("i", { textContent: tools.filter(t => t.group === name).length }));
  button.dataset.group = name;
  return button;
}));
ask.onsubmit = e => e.preventDefault();
ask.oninput = draw;
more.onclick = () => { everything = true; draw(); };
$$(".hero > a").forEach(a => a.addEventListener("click", () => pick(a.dataset.group)));
draw();

// Watching a video: pick a frame, see what was being said.
const seconds = t => t.split(":").reduce((a, b) => a * 60 + +b, 0);
const big = $("#big"), said = $("#said"), reel = $("#reel");
transcript.forEach(([at, text]) => said.append(make("p", {}, make("time", { textContent: at }), text)));
const show = i => {
  big.src = `/img/b${String(i + 1).padStart(2, "0")}.webp`;
  big.alt = `Frame from the launch video at ${frames[i][0]}`;
  $$("button", reel).forEach((b, n) => b.setAttribute("aria-pressed", n === i));
  const line = transcript.findLastIndex(([at]) => seconds(at) <= frames[i][1]);
  $$("p", said).forEach((p, n) => p.classList.toggle("on", n === line));
};
frames.forEach(([at], i) => {
  const button = make("button", { type: "button", onclick: () => show(i) },
    make("img", { src: `/img/f${String(i + 1).padStart(2, "0")}.webp`, alt: "", loading: "lazy" }), make("span", { textContent: at }));
  button.setAttribute("aria-label", `Show the frame at ${at}`);
  reel.append(button);
});
show(7);

// Folders: the same pictures, sorted differently.
const shelves = $("#shelves");
const ratio = items => items.reduce((sum, g) => sum + g.w / g.h, 0);
// Split a group into rows of about the same width, so every row fills its folder exactly.
const rows = (items, most = innerWidth < 600 ? 3 : 6) => {
  const wanted = Math.ceil(ratio(items) / most), each = ratio(items) / wanted;
  const out = [[]];
  for (const g of items) {
    if (out.at(-1).length && ratio(out.at(-1)) + g.w / g.h / 2 > each && out.length < wanted) out.push([]);
    out.at(-1).push(g);
  }
  return out;
};
const pictures = new Map(gallery.map(g => {
  const link = make("a", { href: g.page, title: `${g.title}. ${g.credit}` },
    make("img", { src: `/img/${g.id}.webp`, alt: g.title, width: g.tw, height: g.th, loading: "lazy" }));
  link.style.setProperty("--r", (g.w / g.h).toFixed(3));
  link.style.viewTransitionName = g.id;
  return [g.id, link];
}));
const sort = by => {
  const groups = Object.entries(Object.groupBy(gallery, g => g[by]));
  if (by !== "subject") groups.sort((a, b) => b[1].length - a[1].length);
  shelves.replaceChildren(...groups.map(([name, items]) => {
    const lines = rows(items);
    const shelf = make("div", { className: "shelf" },
      make("h3", {}, `${name}/`, make("i", { textContent: items.length })),
      make("div", {}, ...lines.map(line => make("p", {}, ...line.map(g => pictures.get(g.id))))));
    shelf.style.setProperty("--n", Math.max(...lines.map(ratio)).toFixed(3));
    return shelf;
  }));
  $$(".sort button").forEach(b => b.setAttribute("aria-pressed", b.dataset.by === by));
};
$$(".sort button").forEach(b => b.onclick = () => {
  const calm = matchMedia("(prefers-reduced-motion:reduce)").matches;
  document.startViewTransition && !calm ? document.startViewTransition(() => sort(b.dataset.by)) : sort(b.dataset.by);
});
sort("subject");

$("#lens").oninput = e => e.target.parentElement.style.setProperty("--x", `${e.target.value}%`);

// Search. The same files and the same matching the tool uses, done here in the browser.
const HOME = "https://index.resourceful.ink", SHARDS = 16384n, BLOCK = 320;
const PUBLIC = "https://pd12m.s3.us-west-2.amazonaws.com/images/";
const SKIP = new Set("a an and are as at be been being by for from has have in into is it its of off on or our over that the their them there these they this to was we were which while who will with you your image images photo photos photograph photography picture pictures pic pics shows showing shown depicts depicting features featuring appears possibly various several stock royalty free com www http https jpg png".split(" "));
const words = text => (text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [])
  .filter(w => w.length > 1 && w.length < 25 && !SKIP.has(w))
  .map(w => w.length < 4 || !/[^siu]s$/.test(w) ? w
    : /..ies$/.test(w) && w.length > 4 ? w.slice(0, -3) + "y" : /(ches|shes|xes|sses|zes)$/.test(w) ? w.slice(0, -2) : w.slice(0, -1));
const key = word => new TextEncoder().encode(word).reduce((v, b) => BigInt.asUintN(64, (v ^ BigInt(b)) * 0x100000001B3n), 0xCBF29CE484222325n);
const load = async path => {
  const response = await fetch(`${HOME}/${path}`);
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(response.status);
  return new Response(response.body.pipeThrough(new DecompressionStream("deflate"))).arrayBuffer();
};
const list = async word => {
  const wanted = key(word), raw = await load(`words/${wanted % SHARDS}.bin`);
  if (!raw) return [];
  const n = Number(new BigUint64Array(raw, 0, 1)[0]), keys = new BigUint64Array(raw, 8, n), sizes = new BigUint64Array(raw, 8 + 8 * n, n);
  const at = keys.indexOf(wanted);
  if (at < 0) return [];
  let start = 8 + 16 * n;
  for (let i = 0; i < at; i++) start += Number(sizes[i]);
  const bytes = new Uint8Array(raw, start, Number(sizes[at])), out = [];
  for (let i = 0, sum = 0, value = 0, place = 1; i < bytes.length; i++) {
    value += (bytes[i] & 127) * place;
    if (bytes[i] < 128) { out.push(sum += value); value = 0; place = 1; } else place *= 128;
  }
  return out;
};
let total;
const search = async query => {
  const asked = [...new Set(words(query))].slice(0, 6);
  if (!asked.length) return [];
  total ??= fetch(`${HOME}/meta.json`).then(r => r.json());
  const [meta, ...lists] = await Promise.all([total, ...asked.map(list)]);
  const known = lists.filter(l => l.length).sort((a, b) => a.length - b.length);
  if (!known.length) return [];
  let hits = known[0].filter(i => i < meta.public_domain);
  for (const other of known.slice(1)) {
    const set = new Set(other), both = hits.filter(i => set.has(i));
    if (both.length) hits = both;
  }
  const blocks = new Map();
  hits.forEach(i => { const b = Math.floor(i / BLOCK); blocks.set(b, (blocks.get(b) ?? 0) + 1); });
  const best = [...blocks].sort((a, b) => b[1] - a[1]).slice(0, 8);
  const texts = await Promise.all(best.map(async ([b]) => new TextDecoder().decode(await load(`images/${b}.bin`))));
  return texts.flatMap(t => t.split("\n")).map(line => {
    const [file, w, h, credit, ...rest] = line.split("\t"), title = rest.join(" "), said = words(title);
    const found = asked.filter(a => said.includes(a));
    const early = found.reduce((s, a) => s + 1 / (2 + said.indexOf(a)), 0);
    return { file, w: +w, h: +h, credit, title, score: 4 * found.length + 1.5 * early - .02 * said.length - (w * h > 12e6 ? 1 : 0), any: found.length };
  }).filter(r => r.any).sort((a, b) => b.score - a.score).slice(0, innerWidth < 600 ? 8 : 9);
};
const form = $("#try"), results = $("#results"), status = $("#status");
let latest = 0;
const run = async query => {
  const mine = ++latest, began = performance.now();
  status.textContent = "Searching…";
  try {
    const found = await search(query);
    if (mine !== latest) return;
    results.replaceChildren(...rows(found, innerWidth < 600 ? 2.4 : 5).map(line => make("div", {}, ...line.map(r => {
      const link = make("a", { href: PUBLIC + r.file, target: "_blank", rel: "noopener", title: r.title },
        make("img", { src: PUBLIC + r.file, alt: r.title, width: r.w, height: r.h, decoding: "async", referrerPolicy: "no-referrer" }), make("span", { textContent: `${r.w} × ${r.h}` }));
      link.style.setProperty("--r", (r.w / r.h).toFixed(3));
      return link;
    }))));
    const took = ((performance.now() - began) / 1000).toFixed(1);
    const { public_domain } = await total;
    status.textContent = found.length ? `Searched ${(public_domain / 1e6).toFixed(1)} million images in ${took} seconds, inside your browser.` : `Nothing for “${query}”. Try fewer words.`;
  } catch { if (mine === latest) status.textContent = "The search couldn’t load. Check your connection and try again."; }
};
form.onsubmit = e => { e.preventDefault(); run(form.q.value); };
$$("#ideas button").forEach(b => b.onclick = () => { form.q.value = b.textContent; run(b.textContent); });
new IntersectionObserver(([entry], watcher) => {
  if (entry.isIntersecting) { watcher.disconnect(); if (!latest) run(form.q.value); }
}, { rootMargin: "300px" }).observe(form);

// The last full check
$("#board").append(...checks.map(([tool, name, ok]) =>
  make("li", { className: ok === 1 ? "" : "no-go" }, make("code", { textContent: tool }), ` ${name}${ok === 1 ? "" : ": refused"}`)));

// Install tabs and copy buttons
const tabs = $$("[role=tab]");
const open = tab => tabs.forEach(t => {
  t.setAttribute("aria-selected", t === tab); t.tabIndex = t === tab ? 0 : -1;
  $("#" + t.getAttribute("aria-controls")).hidden = t !== tab;
});
tabs.forEach((t, i) => {
  t.onclick = () => open(t);
  t.onkeydown = e => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (step) { const next = tabs[(i + step + tabs.length) % tabs.length]; open(next); next.focus(); }
  };
});
$$(".cmd").forEach(box => {
  const button = make("button", { type: "button", textContent: "Copy" });
  button.setAttribute("aria-live", "polite");
  button.onclick = async () => {
    try { await navigator.clipboard.writeText($("pre", box).textContent.trim()); button.textContent = "Copied"; }
    catch { getSelection().selectAllChildren($("pre", box)); button.textContent = "Selected"; }
    setTimeout(() => button.textContent = "Copy", 1600);
  };
  box.append(button);
});
