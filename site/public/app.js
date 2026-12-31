const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
const make = (tag, props = {}, ...kids) => { const el = Object.assign(document.createElement(tag), props); el.append(...kids); return el; };
const { gallery, checks, transcript, frames } = window.DATA;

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
