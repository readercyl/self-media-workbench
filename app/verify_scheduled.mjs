// SelfMediaWorkbench · 四端作品列表只读复核脚本（绝不上传、绝不发布、绝不修改任何后台内容）
const cfg = typeof RUN_CONFIG !== "undefined" ? RUN_CONFIG : {};
const PROFILE_ID = cfg.profileId || "Profile 1";
const TITLE = String(cfg.title || "").trim();
const TARGET_PLATFORMS = Array.isArray(cfg.platforms) && cfg.platforms.length
  ? cfg.platforms
  : ["xhs", "dy", "wx", "bili"];

const normText = s => String(s || "").replace(/[\s,，｜|!！?？：:·•\-—_()（）《》“”"'‘’]+/g, "").toLowerCase();
const targetNorm = normText(TITLE);
// 仅在标题足够长时才允许高置信前缀匹配（>=12 字），避免 8 字短前缀撞车
const targetPrefix = targetNorm.length >= 12 ? targetNorm.slice(0, 12) : "";

const PLAT_LIST = {
  xhs: {
    label: "小红书",
    url: "https://creator.xiaohongshu.com/new/note-manager",
  },
  dy: {
    label: "抖音",
    url: "https://creator.douyin.com/creator-micro/content/manage",
  },
  wx: {
    label: "视频号",
    url: "https://channels.weixin.qq.com/platform/post/list",
  },
  bili: {
    label: "B站",
    url: "https://member.bilibili.com/platform/upload-manager/article",
  },
};

function _extractDateTime(str, nowDate = new Date()) {
  const s = String(str || "").replace(/\s+/g, " ");
  const p2 = n => String(n).padStart(2, "0");
  // 1) 带年份格式：YYYY-MM-DD HH:MM(:SS) / YYYY/MM/DD HH:MM / YYYY年M月D日 HH:MM
  let m = s.match(/(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?\s+(\d{1,2}):(\d{2})(?::\d{2})?/);
  if (m) {
    return `${m[1]}-${p2(m[2])}-${p2(m[3])} ${p2(m[4])}:${m[5]}`;
  }
  // 2) 无年份格式：MM-DD HH:MM(:SS) / M月D日 HH:MM（按最近合理年份推断，跨年容错 ±60 天）
  m = s.match(/(?:^|[^\d])(\d{1,2})[-/月](\d{1,2})日?\s+(\d{1,2}):(\d{2})(?::\d{2})?/);
  if (m) {
    const mon = Number(m[1]);
    const day = Number(m[2]);
    if (mon >= 1 && mon <= 12 && day >= 1 && day <= 31) {
      let yr = nowDate.getFullYear();
      const cand = new Date(yr, mon - 1, day);
      const diffDays = (cand.getTime() - nowDate.getTime()) / 86400000;
      if (diffDays < -300) yr += 1;
      else if (diffDays > 300) yr -= 1;
      return `${yr}-${p2(mon)}-${p2(day)} ${p2(m[3])}:${m[4]}`;
    }
  }
  return "";
}

function parseDateTimeNear(text, nowDate = new Date()) {
  const s = String(text || "").replace(/\s+/g, " ");
  // 优先取定时关键词（定时发布/定时发表/定时中/将于）后面的时间，避免误抓投稿时间
  const kwRe = /(?:定时发布|定时发表|定时中|将于)([^0-9]{0,20}\d[\d\s\-/年月日:]{4,24})/g;
  let km;
  while ((km = kwRe.exec(s)) !== null) {
    const dtAfterKw = _extractDateTime(km[1], nowDate);
    if (dtAfterKw) return dtAfterKw;
  }
  return _extractDateTime(s, nowDate);
}

function matchCardSnippet(cardText, nowDate = new Date()) {
  const clean = String(cardText || "").replace(/\s+/g, " ").trim();
  if (!clean || !targetNorm) return { found: false };
  const normCard = normText(clean);
  const hitFull = normCard.includes(targetNorm);
  const hitPrefix = !hitFull && targetPrefix.length >= 12 && normCard.includes(targetPrefix);
  if (!hitFull && !hitPrefix) return { found: false };
  const dt = parseDateTimeNear(clean, nowDate);
  const isScheduled = /定时发布|定时发表|定时中|将于/.test(clean);
  return {
    found: true,
    scheduled_at: dt,
    is_scheduled: isScheduled,
    exact: hitFull,
    snippet: clean.slice(0, 140),
  };
}

function matchInCards(cards, nowDate = new Date()) {
  if (!Array.isArray(cards) || !cards.length || !targetNorm) return { found: false };
  let best = null;
  for (const card of cards) {
    const res = matchCardSnippet(card, nowDate);
    if (!res.found) continue;
    if (!best) { best = res; continue; }
    // 优先级：精确命中 > 明确带定时状态 > 带时间
    const score = r => (r.exact ? 4 : 0) + (r.is_scheduled ? 2 : 0) + (r.scheduled_at ? 1 : 0);
    if (score(res) > score(best)) best = res;
  }
  return best || { found: false };
}

async function readPageCards(page, plat) {
  return await page.evaluate(({ tNorm, tPref, isWx }) => {
    const norm = s => String(s || "").replace(/[\s,，｜|!！?？：:·•\-—_()（）《》“”"'‘’]+/g, "").toLowerCase();
    const out = [];
    const seen = new Set();
    const roots = [document];
    const collectRoots = (r) => {
      for (const el of r.querySelectorAll("*")) {
        if (el.shadowRoot) { roots.push(el.shadowRoot); collectRoots(el.shadowRoot); }
      }
    };
    if (isWx) collectRoots(document);

    for (const root of roots) {
      for (const el of root.querySelectorAll("div, li, tr, article, section")) {
        const txt = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
        if (!txt || txt.length > 420 || txt.length < Math.min(4, tNorm.length)) continue;
        const n = norm(txt);
        const hit = n.includes(tNorm) || (tPref.length >= 12 && n.includes(tPref));
        if (!hit) continue;
        // 向上找到包含本条作品状态/时间的最小卡片祖先（限制长度 <= 420 防止串到整张列表）
        let card = el;
        let cur = el.parentElement;
        for (let up = 0; up < 5 && cur; up++) {
          const pTxt = (cur.innerText || cur.textContent || "").replace(/\s+/g, " ").trim();
          if (pTxt.length > 420) break;
          card = cur;
          if (/(?:定时发布|定时发表|定时中|将于)[\s\S]{0,24}\d{1,2}:\d{2}/.test(pTxt)) break;
          cur = cur.parentElement;
        }
        const finalTxt = (card.innerText || card.textContent || "").replace(/\s+/g, " ").trim();
        if (finalTxt && !seen.has(finalTxt)) {
          seen.add(finalTxt);
          out.push(finalTxt);
        }
      }
    }
    const bodyTxt = isWx
      ? roots.map(r => (r.body?.innerText || r.textContent || "")).join(" ").replace(/\s+/g, " ").trim()
      : (document.body?.innerText || "").replace(/\s+/g, " ").trim();
    return { cards: out, head: bodyTxt.slice(0, 500), bodyLen: bodyTxt.length };
  }, { tNorm: targetNorm, tPref: targetPrefix, isWx: plat === "wx" });
}

const results = [];
let task = null;
if (typeof listTaskSpaces === "function" || typeof createTaskSpace === "function") {
  try {
    task = await createTaskSpace("ai-media-verify-scheduled", { profileId: PROFILE_ID });
    const page = task.page("p1");
    for (const pk of TARGET_PLATFORMS) {
      const meta = PLAT_LIST[pk];
      if (!meta) continue;
      try {
        await page.goto(meta.url, { timeout: 25000, waitUntil: "domcontentloaded" }).catch(() => {});
        let snap = { cards: [], head: "", bodyLen: 0 };
        for (let i = 0; i < 10; i++) {
          await page.waitForTimeout(1000);
          if (i === 2) {
            await page.evaluate(() => window.scrollBy(0, 320)).catch(() => {});
          }
          snap = await readPageCards(page, pk).catch(() => ({ cards: [], head: "", bodyLen: 0 }));
          if (/扫码登录|短信登录|请先登录|微信扫一扫/.test(snap.head)) {
            break;
          }
          if (snap.cards.length > 0 || (snap.bodyLen > 260 && i >= 4)) {
            break;
          }
        }
        if (/扫码登录|短信登录|请先登录|微信扫一扫/.test(snap.head)) {
          results.push({ platform: pk, label: meta.label, found: false, status: "login_required", scheduled_at: "", message: `${meta.label}登录已过期，请先扫码登录` });
          continue;
        }
        const m = matchInCards(snap.cards);
        if (m.found && m.is_scheduled && m.scheduled_at) {
          results.push({
            platform: pk,
            label: meta.label,
            found: true,
            status: "scheduled",
            scheduled_at: m.scheduled_at,
            message: `已从后台作品列表核实定时发布（${m.scheduled_at}）`,
          });
        } else if (m.found && m.scheduled_at) {
          results.push({
            platform: pk,
            label: meta.label,
            found: true,
            status: "warning",
            scheduled_at: m.scheduled_at,
            message: `后台列表已找到该作品（${m.scheduled_at}，未见定时字样，请核对是否已发布或审核中）`,
          });
        } else if (m.found) {
          results.push({
            platform: pk,
            label: meta.label,
            found: true,
            status: "warning",
            scheduled_at: "",
            message: `后台已找到该作品，但未识别到明确时间，请打开列表核对`,
          });
        } else {
          results.push({
            platform: pk,
            label: meta.label,
            found: false,
            status: "not_found",
            scheduled_at: "",
            message: `${meta.label}后台列表暂未查到该作品，可继续预填或重试`,
          });
        }
      } catch (e) {
        results.push({
          platform: pk,
          label: meta.label,
          found: false,
          status: "error",
          scheduled_at: "",
          message: `${meta.label}作品列表读取失败，请重试`,
        });
      }
    }
  } finally {
    if (task) await task.finish({ keep: [] }).catch(() => {});
  }
  console.log("VERIFY_RESULT:" + JSON.stringify({ results }));
}
