"use strict";

const select = (selector, scope = document) => scope.querySelector(selector);
const all = (selector, scope = document) => Array.from(scope.querySelectorAll(selector));
const articles = all("main article");
const chapters = all("#chapters li > a");
const outline = select("#outline");
const menu = select("#menu");
const search = select("#search");
const drawer = select("#contents");
const mobile = matchMedia("(max-width: 900px)");
const bookTitle = document.title;
const resumeKey = "codebase-handbook-v1";
let current, headings = [], sectionLinks = [];

function toggleDrawer(open) {
  open = open && mobile.matches;
  document.body.classList.toggle("drawer", open);
  menu.setAttribute("aria-expanded", String(open));
  select("#shade").hidden = !open;
  select("#reading").inert = open;
  select(".masthead").inert = open;
  if (open) select("#close").focus();
  else if (mobile.matches) menu.focus({preventScroll: true});
}

menu.onclick = () => toggleDrawer(true);
select("#close").onclick = select("#shade").onclick = () => toggleDrawer(false);
mobile.addEventListener("change", () => toggleDrawer(false));

function setCurrent(link, selected) {
  if (selected) link.setAttribute("aria-current", "location");
  else link.removeAttribute("aria-current");
}

function mountChapter(article) {
  const index = articles.indexOf(article);
  current = article;
  articles.forEach((node, i) => {
    node.hidden = i !== index;
    setCurrent(chapters[i], i === index);
  });
  document.title = select("h1", current).textContent + " · " + bookTitle;
  select("#up").href = "#" + article.id;
  headings = all(".prose h2, .prose h3", article);
  select(".mini-outline")?.remove();
  outline.replaceChildren();
  headings.forEach(heading => {
    const link = document.createElement("a");
    link.href = "#" + heading.id;
    link.textContent = heading.textContent.replace(/§$/, "");
    if (heading.tagName === "H3") link.className = "sub";
    outline.append(link);
  });
  const mini = outline.cloneNode(true);
  mini.removeAttribute("id");
  mini.className = "mini-outline";
  chapters[index].after(mini);
  sectionLinks = all("a", outline).map((link, i) => [link, mini.children[i]]);
  drawer.scrollTop += chapters[index].getBoundingClientRect().top - 200;
  select("#rail").scrollTop = 0;
}

function updateProgress() {
  const edge = select(".masthead").offsetHeight + 36;
  let active = -1;
  headings.forEach((section, i) => {
    if (section.getClientRects().length && section.getBoundingClientRect().top <= edge) active = i;
  });
  if (active !== updateProgress.previous || current !== updateProgress.chapter) {
    sectionLinks.forEach((links, i) => links.forEach(a => setCurrent(a, i === active)));
    updateProgress.previous = active;
    updateProgress.chapter = current;
    const link = sectionLinks[active]?.[0];
    if (link) {
      const rail = select("#rail");
      const y = link.getBoundingClientRect().top;
      if (y < edge || y > innerHeight - 60) rail.scrollTop += y - edge - 30;
    }
    try {
      localStorage.setItem(resumeKey, headings[active]?.id || current.id);
    } catch { /* A local file or private window can disable storage. */ }
  }
  const extent = document.documentElement.scrollHeight - innerHeight;
  const fraction = extent > 0 ? Math.min(1, Math.max(0, scrollY / extent)) : 1;
  const progress = 100 * (articles.indexOf(current) + fraction) / articles.length;
  select("#track div").style.width = progress + "%";
  select("#status").textContent = Math.floor(progress) + "%";
}

function showLocation() {
  let target;
  try {
    target = document.getElementById(decodeURIComponent(location.hash.slice(1)));
  } catch { /* malformed fragment */ }
  if (target?.id === "reading" && current) return;
  const article = target?.closest("article") || articles[0];
  if (article !== current) mountChapter(article);
  if (target?.closest("article")) {
    for (let el = target.parentElement; el; el = el.parentElement) {
      if (el.tagName === "DETAILS") el.open = true;
    }
    target.scrollIntoView({block: "start"});
  } else {
    scrollTo(0, 0);
  }
  updateProgress();
}

let pending = false;
function scheduleProgress() {
  if (pending) return;
  pending = true;
  requestAnimationFrame(() => { pending = false; updateProgress(); });
}
window.addEventListener("hashchange", showLocation);
window.addEventListener("resize", scheduleProgress);
window.addEventListener("scroll", scheduleProgress, {passive: true});
document.addEventListener("toggle", scheduleProgress, true);
document.addEventListener("click", event => {
  const link = event.target.closest("a[href^='#']");
  if (!link || link.dataset.source || link.classList.contains("skip")) return;
  if (document.body.classList.contains("drawer")) toggleDrawer(false);
  if (link.hash === location.hash) {
    event.preventDefault();
    showLocation();
  }
});

try {
  const saved = document.getElementById(localStorage.getItem(resumeKey));
  if (saved?.closest("article") && !location.hash) {
    const resume = select("#resume");
    resume.hidden = false;
    resume.href = "#" + saved.id;
    resume.textContent = "继续阅读 · " + select("h1", saved.closest("article")).textContent;
    resume.onclick = () => { resume.hidden = true; };
  }
} catch { /* Bookmarks and links work without storage. */ }

// Index the rendered prose. Hidden answers and other chapters remain searchable.
const searchIndex = [];
articles.forEach(article => {
  const title = select("h1", article).textContent;
  let section = article;
  all("h1, h2, h3, h4, p, li, tr, pre, summary", article).forEach(node => {
    if (/^H[234]$/.test(node.tagName)) section = node;
    if (node.tagName === "LI" && select("p, ul, ol", node)) return;
    const text = node.textContent.replace(/§$/, "").replace(/\s+/g, " ").trim();
    if (!text) return;
    if (!node.id) node.id = section.id + "-result-" + searchIndex.length;
    searchIndex.push({title, node, text, lower: text.toLowerCase()});
  });
});

function runSearch() {
  const query = search.value.trim().toLowerCase();
  const list = select("#results");
  list.replaceChildren();
  select("#chapters").hidden = Boolean(query);
  if (!query) {
    select("#found").textContent = "";
    return;
  }
  const terms = query.split(/\s+/);
  const hits = searchIndex.filter(row => terms.every(part => row.lower.includes(part)));
  select("#found").textContent = hits.length
    ? "找到 " + hits.length + " 处" + (hits.length > 40 ? "，显示前 40 处" : "")
    : "没有匹配内容，请尝试其他关键词。";
  hits.slice(0, 40).forEach(({title, node, text, lower}) => {
    const item = document.createElement("li");
    const link = document.createElement("a");
    const label = document.createElement("small");
    const mark = document.createElement("mark");
    link.href = "#" + node.id;
    label.textContent = title;
    const pos = lower.indexOf(terms[0]);
    const end = pos + terms[0].length;
    mark.textContent = text.slice(pos, end);
    link.append(label, (pos > 18 ? "…" : "") + text.slice(Math.max(0, pos - 18), pos),
      mark, text.slice(end, end + 40) + (text.length > end + 40 ? "…" : ""));
    item.append(link);
    list.append(item);
  });
}

search.addEventListener("input", runSearch);
document.addEventListener("keydown", event => {
  if (select("#source-dialog").open) return;
  if (event.key === "Escape") {
    if (search.value) {
      search.value = "";
      runSearch();
      search.focus();
    } else if (document.body.classList.contains("drawer")) toggleDrawer(false);
    else search.blur();
  } else if (event.key === "/" && event.target.tagName !== "INPUT" &&
             !event.metaKey && !event.ctrlKey && !event.altKey) {
    event.preventDefault();
    if (mobile.matches) toggleDrawer(true);
    search.focus();
  } else if (event.key === "Enter" && event.target === search) {
    select("#results a")?.click();
  }
});

const dialog = select("#source-dialog");
const copy = select("#copy-path");
all("[data-source]").forEach(link => {
  link.title = link.dataset.source;
  if (location.protocol === "file:") {
    link.href = link.dataset.local;
    link.target = "_blank";
    link.rel = "noopener";
  } else {
    link.onclick = event => {
      event.preventDefault();
      select("code", dialog).textContent = link.dataset.source;
      copy.textContent = "复制路径";
      dialog.showModal();
    };
  }
});
select("#dismiss").onclick = () => dialog.close();
async function copyText(node, button) {
  try {
    await navigator.clipboard.writeText(node.textContent);
    button.textContent = "已复制";
  } catch {
    window.getSelection().selectAllChildren(node);
    button.textContent = "请手动复制选中内容";
  }
}

copy.onclick = () => copyText(select("code", dialog), copy);
all(".prose pre").forEach(pre => {
  const code = select("code", pre);
  if (!code) return;
  const box = document.createElement("div");
  box.className = "codebox";
  const header = document.createElement("div");
  const button = document.createElement("button");
  header.textContent = code.className.replace(/^language-/, "") || "text";
  button.textContent = "复制代码";
  button.onclick = async () => {
    await copyText(code, button);
    setTimeout(() => { button.textContent = "复制代码"; }, 2500);
  };
  header.append(button);
  pre.replaceWith(box);
  box.append(header, pre);
});

function makeLab(lab) {
  const [k, weight] = all("input", lab);
  const [kDisplay, weights] = all("output", lab);
  const rows = [
    ["runtime.py", 1, null], ["pipeline.py", 2, 2],
    ["vectorstore.py", 3, 3], ["embeddings.py", null, 1]
  ];
  function calculate() {
    const a = Number(weight.value), b = 2 - a;
    const rrf = (w, rank) => rank ? w / (Number(k.value) + rank) : 0;
    kDisplay.textContent = "k = " + k.value;
    weights.textContent = a.toFixed(2) + " / " + b.toFixed(2);
    const scored = rows.map(([name, x, y]) => [name, x, y, rrf(a, x) + rrf(b, y)]);
    scored.sort((x, y) => y[3] - x[3]);
    const body = select("tbody", lab);
    body.replaceChildren();
    scored.forEach(([name, x, y, score]) => {
      const row = body.insertRow();
      [name, x, y, score.toFixed(6)].forEach(v => { row.insertCell().textContent = v ?? "—"; });
    });
  }
  lab.oninput = calculate;
  select("button", lab).onclick = () => {
    k.value = "60";
    weight.value = "1";
    calculate();
  };
  calculate();
}
all(".rrf:not(.recall-lab)").forEach(makeLab);

function makeRecallLab(lab) {
  const [cutoff, route] = all("input", lab);
  const [kLabel, rankLabel, recall, precision, reciprocal] = all("output", lab);
  const list = select(".ranking", lab);
  function calculate() {
    const k = Number(cutoff.value), rank = Number(route.value);
    kLabel.textContent = "K = " + k;
    rankLabel.textContent = "#" + rank;
    const files = ["graph/nodes.py", "api/schemas.py", "config/settings.py", "memory/simple.py"];
    files.splice(rank - 1, 0, "api/routes.py");
    const hits = [];
    list.replaceChildren();
    files.forEach((file, i) => {
      const relevant = file.startsWith("api/");
      const entry = document.createElement("li");
      entry.textContent = file + (relevant ? "  ✓ 相关" : "");
      if (relevant) entry.classList.add("relevant");
      if (i === k) entry.classList.add("cutoff");
      if (i >= k) entry.classList.add("outside");
      else if (relevant) hits.push(i + 1);
      list.append(entry);
    });
    const ratio = denominator => hits.length + "/" + denominator + " · " +
      (100 * hits.length / denominator).toFixed(1) + "%";
    recall.textContent = ratio(2);
    precision.textContent = ratio(k);
    reciprocal.textContent = hits.length ? "1/" + hits[0] + " · " + (1 / hits[0]).toFixed(2) : "0";
  }
  lab.oninput = calculate;
  select("button", lab).onclick = () => {
    cutoff.value = "3";
    route.value = "4";
    calculate();
  };
  calculate();
}
all(".recall-lab").forEach(makeRecallLab);

let collapsed = [];
select("#print").onclick = () => window.print();
window.addEventListener("beforeprint", () => {
  collapsed = all("details:not([open])");
  collapsed.forEach(node => { node.open = true; });
});
window.addEventListener("afterprint", () => {
  collapsed.forEach(node => { node.open = false; });
  scheduleProgress();
});
showLocation();
