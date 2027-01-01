const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
const make = (tag, props = {}, ...kids) => { const el = Object.assign(document.createElement(tag), props); el.append(...kids); return el; };
const { gallery, checks, transcript, frames, pages, past } = window.DATA;

// The tools, found the way src/resourceful/search.py and meaning.py find them: one judge counts shared words,
// the other compares meanings. Meanings are 1.7 MB, so they wait until someone wants to search.
const { objects, tools, words: { ignored, vague, same } } = window.TOOLS;
const IGNORED = new Set(ignored.split(" ")), VAGUE = new Set(vague.split(" ")), SAME = new Map(Object.entries(same));
const terms = text => new Set((text.toLowerCase().match(/[a-z0-9]+/g) ?? []).filter(w => !IGNORED.has(w)).map(w => {
  w = SAME.get(w) ?? w;
  if (w.length > 3 && w.endsWith("s") && !w.endsWith("ss")) w = w.slice(0, -1);
  return SAME.get(w) ?? w;
}));
const isOurs = t => t.group === "Built in";
const plainName = t => isOurs(t) ? t.name.replaceAll("_", " ") : t.name.replaceAll("mcp", " ").replaceAll("server", " ");
// How much each word counts for each tool, and how many tools have it.
const weigh = (asks = []) => {
  const seenIn = new Map(), weights = tools.map((t, i) => {
    const found = new Map(), asked = asks[i]?.[1].split(" ") ?? [], name = terms(plainName(t));
    const texts = isOurs(t) ? [[4, name], [3, terms(t.more)], [1.5, terms(`${t.about} ${t.also}`)], [1.5, asked]]
      : [[4, name], [3, terms(t.about)], [1, terms(t.group)], [.8, t.also.split(" ")], [2, asked]];
    for (const [weight, list] of texts)
      for (const w of list) found.set(w, Math.max(found.get(w) ?? 0, weight * (isOurs(t) ? 1.3 : 1)));
    for (const w of found.keys()) seenIn.set(w, (seenIn.get(w) ?? 0) + 1);
    return found;
  });
  return { seenIn, weights };
};
let byWords = weigh(), byMeaning;
const inflate = response => new Response(response.body.pipeThrough(new DecompressionStream("deflate"))).arrayBuffer();
const loadMeanings = async () => {
  const [asks, packed] = await Promise.all(["/asks.json", "/meaning.bin"].map(async path => {
    const response = await fetch(path);
    if (!response.ok) throw new Error(response.status);
    return path.endsWith("json") ? response.json() : inflate(response);
  }));
  const text = (from, size) => new TextDecoder().decode(new Uint8Array(packed, from, size));
  const head = JSON.parse(text(0, 100)), { width } = head, start = 100 + head.words;
  const owners = asks.flatMap(([count], i) => Array(count).fill(i));
  if (asks.length !== tools.length || owners.length !== head.known) throw new Error("Made for other tools");
  const pieces = new Map(text(100, head.words).split("\n").map((piece, i) => [piece, i])), longest = Math.max(...[...pieces.keys()].map(p => p.length));
  const table = new Int8Array(packed, start, head.pieces * width), known = new Int8Array(packed, start + table.length);
  // Longest known piece first. A word with an unknown part is left out.
  const split = text => (text.toLowerCase().normalize("NFD").replace(/\p{Mn}/gu, "").match(/[\p{L}\p{N}]+|[^\p{L}\p{N}\s]/gu) ?? []).flatMap(word => {
    const parts = [];
    for (let from = 0, to; from < word.length; from = to) {
      for (to = Math.min(word.length, from + longest); to > from; to--) {
        const piece = pieces.get((from ? "##" : "") + word.slice(from, to));
        if (piece !== undefined) { parts.push(piece); break; }
      }
      if (to === from) return [];
    }
    return parts;
  });
  const unit = v => { const size = Math.hypot(...v) || 1; return v.map(x => x / size); };
  const row = (numbers, i) => Array.from(numbers.subarray(i * width, (i + 1) * width));
  const vector = text => unit(split(text).reduce((sum, i) => sum.map((x, n) => x + table[i * width + n]), Array(width).fill(0)));
  const alike = (a, b) => a.reduce((sum, x, n) => sum + x * b[n], 0);
  const asked = owners.map((_, i) => unit(row(known, i)));
  const abouts = tools.map(t => vector(`${plainName(t)}. ${t.about} ${isOurs(t) ? t.also : t.group}`));
  byWords = weigh(asks);
  byMeaning = query => {
    const meant = vector(query), closest = Array(tools.length).fill(0);
    asked.forEach((ask, i) => { closest[owners[i]] = Math.max(closest[owners[i]], alike(ask, meant)); });
    return closest.map((ask, i) => ask + .5 * alike(abouts[i], meant));
  };
};
// Best first, with scores. Until the meanings are here, only tools that share a word.
const match = query => {
  const asked = [...terms(query)], { seenIn, weights } = byWords;
  const shared = weights.map(found => {
    const hits = asked.filter(w => found.has(w));
    return hits.reduce((sum, w) => sum + found.get(w) * Math.log(1 + tools.length / seenIn.get(w)) * (VAGUE.has(w) ? .4 : 1), 0) * hits.length / (asked.length || 1);
  });
  const top = Math.max(...shared), meant = byMeaning?.(query);
  const scored = tools.map((t, i) => [t, (meant?.[i] ?? 0) + .8 * shared[i] / (top + 8) + (isOurs(t) ? .05 : 0)])
    .filter((_, i) => meant || shared[i]).sort((a, b) => b[1] - a[1]).slice(0, 5);
  return scored.filter(([, score]) => score >= scored[0][1] * .6);
};
const find = query => {
  const exact = tools.find(t => t.name === query);
  return exact ? [exact] : match(query).map(([t]) => t);
};
const PICTURES = [[/learn_site/, "stencil"], [/value_history/, "hourglass"], [/video|youtube/, "reel"], [/image|icon/, "camera"], [/document/, "page"], [/brand|app_store/, "shop"], [/page|site|web/, "glass"]];
const picture = t => isOurs(t) ? PICTURES.find(([p]) => p.test(t.name))?.[1] ?? "key" : objects[t.group];
const found = $("#found"), count = $("#count"), more = $("#more"), ask = $("#ask");
let group = "Built in", everything = false, loading = false, failed = false;
const prepare = async () => {
  if (loading || byMeaning) return;
  loading = true;
  failed = await loadMeanings().then(() => false, () => true);
  loading = false;
  if (ask.q.value.trim()) draw();
};
const draw = () => {
  const query = ask.q.value.trim(), matching = query ? find(query) : tools.filter(t => t.group === group), few = innerWidth < 600 ? 5 : 9;
  const shown = query || everything ? matching : matching.slice(0, few);
  if (query && !failed) prepare();
  $$("#groups button").forEach(b => b.setAttribute("aria-pressed", !query && b.dataset.group === group));
  count.textContent = query ? (loading ? "Searching…" : matching.length ? (byMeaning ? "What your agent would see" : "Closest matches") : "Nothing for that. Try other words, or suggest a tool on GitHub.") : `${group}, ${matching.length} tools`;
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
ask.q.onfocus = prepare;
more.onclick = () => { everything = true; draw(); };
$$(".hero > a").forEach(a => a.addEventListener("click", () => pick(a.dataset.group)));
draw();

// Teaching it a page: pick something on the first, and the same hole opens in the others.
const LINES = [["number", "dim"], ["title", "big"], ["date", ""], ["author", ""], ["status", ""]];
const picked = new Set(["title", "date", "author"]);
const sheets = $("#sheets"), got = $("#got");
pages.forEach((page, i) => {
  const first = i === 0;
  const sheet = make("article", { className: first ? "sheet first" : "sheet" });
  LINES.forEach(([key, look]) => {
    const pick = first && key !== "number";
    const line = make(pick ? "button" : "div", { className: look, textContent: page[key] });
    if (pick) { line.type = "button"; line.onclick = () => { picked.has(key) ? picked.delete(key) : picked.add(key); cut(); }; }
    line.dataset.key = key;
    sheet.append(line);
  });
  if (!first) sheet.setAttribute("aria-label", `RFC ${page.number.replace(/\D/g, "")}, covered by the stencil`);
  sheets.append(sheet);
});
function cut() {
  $$(".sheet", sheets).forEach((sheet, i) => $$("[data-key]", sheet).forEach(line => {
    const on = picked.has(line.dataset.key);
    if (line.tagName === "BUTTON") line.setAttribute("aria-pressed", on);
    else { line.classList.toggle("hole", on); line.setAttribute("aria-hidden", i > 0 && !on); }
  }));
  const keys = LINES.map(([key]) => key).filter(key => picked.has(key));
  const row = (cell, page) => make("tr", {}, ...keys.map(key => make(cell, { textContent: page ? page[key] : key },
    ...(page?.unsure?.includes(key) ? [make("span", { className: "maybe", textContent: "not sure" })] : []))));
  got.replaceChildren(make("caption", { textContent: keys.length ? "What your agent gets" : "Pick something on the first page" }),
    make("thead", {}, row("th")), make("tbody", {}, ...pages.map(page => row("td", page))));
}
cut();

// Looking back: one value from old copies of one page.
const chart = $("#chart"), W = innerWidth < 560 ? 560 : 1200, H = 420, START = 6;
const points = past.history.map(({ date, value }) => ({ date, value, n: +value.replace(/,/g, ""), t: Date.parse(date) }));
const svg = (tag, props, ...kids) => {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(props).forEach(([k, v]) => el.setAttribute(k, v)); el.append(...kids); return el;
};
const from = Date.parse("2013-01-01"), to = Date.parse("2027-01-01"), low = 4e6, high = 7.5e6;
const left = W < 600 ? 56 : 40, x = t => left + (t - from) / (to - from) * (W - left - 20), y = n => H - 40 - (n - low) / (high - low) * (H - 70);
const plot = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label":
  `Articles in English Wikipedia, rising from ${points[0].value} in ${points[0].date.slice(0, 4)} to ${points.at(-1).value} in ${points.at(-1).date.slice(0, 4)}` });
[4, 5, 6, 7].forEach(m => plot.append(svg("line", { class: "grid", x1: left, x2: W - 20, y1: y(m * 1e6), y2: y(m * 1e6) }),
  svg("text", { x: 0, y: y(m * 1e6) + 6 }, `${m}m`)));
[2014, 2017, 2020, 2023, 2026].forEach(year => plot.append(svg("text", { x: x(Date.parse(`${year}-01-01`)), y: H - 6, "text-anchor": "middle" }, year)));
past.redesigns.forEach(date => plot.append(svg("line", { class: "cut", x1: x(Date.parse(date)) + 14, x2: x(Date.parse(date)) + 14, y1: 24, y2: H - 40 }),
  svg("text", { x: x(Date.parse(date)) + 4, y: 20, "text-anchor": "end" }, "Redesigned here")));
plot.append(svg("path", { class: "line", d: points.map((p, i) => `${i ? "L" : "M"}${x(p.t)} ${y(p.n)}`).join("") }));
const dots = points.map(p => svg("circle", { class: "dot", cx: x(p.t), cy: y(p.n), r: 9 }));
plot.append(...dots);
const tip = make("div", { className: "tip" }), nice = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
function point(i) {
  const p = points[i], middle = x(p.t) / W * 100;
  dots.forEach((d, n) => d.classList.toggle("on", n === i));
  tip.replaceChildren(make("b", { textContent: p.value }), nice.format(p.t));
  tip.style.top = `${y(p.n) / H * plot.getBoundingClientRect().height}px`;
  const half = tip.offsetWidth / 2 / (chart.offsetWidth || 1) * 100;
  tip.style.left = `${Math.min(100 - half, Math.max(half, middle))}%`;
}
plot.onpointermove = plot.onpointerdown = e => {
  const box = plot.getBoundingClientRect(), at = (e.clientX - box.left) / box.width * W;
  point(points.reduce((best, p, i) => Math.abs(x(p.t) - at) < Math.abs(x(points[best].t) - at) ? i : best, 0));
};
chart.append(plot, tip, make("details", {}, make("summary", { textContent: "See the numbers" }),
  make("table", {}, make("tbody", {}, ...points.map(p => make("tr", {}, make("th", { textContent: nice.format(p.t) }), make("td", { textContent: p.value })))))));
point(START); addEventListener("resize", () => point(Math.max(0, dots.findIndex(d => d.classList.contains("on")))));
document.fonts.ready.then(() => point(START));
// End of looking back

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
  return inflate(response);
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
