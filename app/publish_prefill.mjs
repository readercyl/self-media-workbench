// SelfMediaWorkbench · 四端内容发布页预填与定时提交脚本（由 pipeline.py 注入 RUN_CONFIG 后经 ego-browser nodejs 执行）
// 三条硬红线：
// 1. 严禁「立即发布」；仅当显式开启 autoSubmit + 存在 scheduleAt + 全项核对零警告 + 提交按钮可用时才提交定时；
// 2. 严禁关闭任何发布页或用户原有标签页；
// 3. 先扫描 Profile 1 全部已开空间复用同平台标签页，缺哪个才在专用空间按需新开并保留。

const fs = await import("node:fs/promises");

const cfg = typeof RUN_CONFIG !== "undefined" ? RUN_CONFIG : {};
const PROFILE_ID = cfg.profileId || "Profile 1";
const TARGET_PLATFORMS = Array.isArray(cfg.platforms) && cfg.platforms.length
  ? cfg.platforms
  : ["xhs", "dy", "wx", "bili"];
const VIDEO_PATH = String(cfg.videoPath || "");
const VIDEO_DURATION = Number.isFinite(Number(cfg.videoDuration)) ? Number(cfg.videoDuration) : null;
const COV_34 = String(cfg.cover3x4Path || "");
const COV_169 = String(cfg.cover16x9Path || "");
const COV_43 = String(cfg.cover4x3Path || "");
const TITLE = String(cfg.title || "").trim();
const BODY = String(cfg.body || "").trim();
const TAGS = Array.isArray(cfg.tags) ? cfg.tags.map(t => String(t || "").replace(/^#/, "").trim()).filter(Boolean) : [];
const TAG_LINE = TAGS.map(t => "#" + t).join(" ");
const FORCE_REPLACE = Boolean(cfg.forceReplace);
const DECLARATION = String(cfg.declaration || "personal_opinion").trim(); // "personal_opinion" | "ai_generated" | "none"
const XHS_AI_NOTE = cfg.xhsAiNote !== false;
const ENABLE_ORIGINAL = cfg.enableOriginal !== false;
const WX_HIDE_LOCATION = cfg.wxHideLocation !== false;
const BILI_PARTITION = String(cfg.biliPartition || "人工智能").trim();
const BILI_DESC = String(cfg.biliDesc || "").trim();
const SCHEDULE_AT = String(cfg.scheduleAt || "").trim(); // "YYYY-MM-DD HH:MM" or ""
const PLATFORM_SCHEDULES = (cfg.platformSchedules && typeof cfg.platformSchedules === "object") ? cfg.platformSchedules : {};
const AUTO_SUBMIT = Boolean(cfg.autoSubmit) && Boolean(SCHEDULE_AT);
const PROGRESS_PATH = String(cfg.progressPath || "");
const DEDICATED_SPACE_NAME = "ai-media-publish-prefill";

const PLAT_META = {
  xhs: {
    label: "小红书",
    host: "creator.xiaohongshu.com",
    publishUrl: "https://creator.xiaohongshu.com/publish/publish?from=menu&target=video",
    isPublishUrl: u => /creator\.xiaohongshu\.com\/publish\/publish/i.test(u),
  },
  dy: {
    label: "抖音",
    host: "creator.douyin.com",
    publishUrl: "https://creator.douyin.com/creator-micro/content/post/video?enter_from=publish_page",
    isPublishUrl: u => /creator\.douyin\.com\/creator-micro\/content\/post\/video/i.test(u),
  },
  wx: {
    label: "视频号",
    host: "channels.weixin.qq.com",
    publishUrl: "https://channels.weixin.qq.com/platform/post/create",
    isPublishUrl: u => /channels\.weixin\.qq\.com\/platform\/post\/create/i.test(u),
  },
  bili: {
    label: "B站",
    host: "member.bilibili.com",
    publishUrl: "https://member.bilibili.com/platform/upload/video/frame",
    isPublishUrl: u => /member\.bilibili\.com\/platform\/upload\/video/i.test(u),
  },
};

const FORBIDDEN_BTN_RE = /^(立即发布|立即投稿|确认发布|提交稿件)$/;
function assertSafeActionLabel(label, allowScheduledSubmit = false) {
  const clean = String(label || "").replace(/\s+/g, "").trim();
  if (!allowScheduledSubmit && /^(发布|发表|立即发布|立即投稿|定时发布|确认发布|提交稿件)$/.test(clean)) {
    throw new Error(`安全拦截：禁止在非定时提交步骤点击「${clean}」`);
  }
  if (allowScheduledSubmit && (!AUTO_SUBMIT || !SCHEDULE_AT)) {
    throw new Error(`安全拦截：仅在定时模式且显式开启自动提交时才允许点击「${clean}」`);
  }
}

function sanitizeWechatShortTitle(raw) {
  let s = String(raw || "").trim();
  if (!s) return "";
  // 去掉竖线后的副标题（例如「｜附提示词」）以贴合视频号 16 字限制与符号限制
  if (/[｜|]/.test(s)) {
    s = s.split(/[｜|]/)[0].trim();
  }
  // 逗号换空格（视频号官方提示：逗号可用空格代替）
  s = s.replace(/[,，]+/g, " ");
  // 仅保留中英文数字、空白及视频号允许的符号（书名号、引号、冒号、加号、问号、百分号、摄氏度）
  s = s.replace(/[^\u4e00-\u9fa5A-Za-z0-9\s《》“”"'‘’：:+＋?？%％℃°]/g, "");
  s = s.replace(/\s+/g, " ").trim();
  return s;
}

function wechatShortTitleWeight(str) {
  // 视频号短标题按中文=1、半角字母/数字/空格=0.5 计，上限 16
  let w = 0;
  for (const ch of String(str || "")) {
    w += /[\x00-\x7F]/.test(ch) ? 0.5 : 1;
  }
  return w;
}

function buildWechatShortTitle(rawTitle) {
  let raw = String(rawTitle || "").trim();
  if (!raw) return "";
  if (/[｜|]/.test(raw)) raw = raw.split(/[｜|]/)[0].trim();
  // 用占位符标记原逗号位置，保留该处停顿空格；先取消非逗号处（如中英文之间）的空格
  const withMark = raw.replace(/[,，]+/g, "\u0001");
  let s = withMark
    .replace(/[^\u4e00-\u9fa5A-Za-z0-9\s\u0001《》“”"'‘’：:+＋?？%％℃°]/g, "")
    .replace(/[ \t\u0001]*\u0001[ \t\u0001]*/g, "\u0001")
    .replace(/[ \t]+/g, "")
    .replace(/^\u0001+|\u0001+$/g, "")
    .trim();
  const restore = str => str.replace(/\u0001+/g, " ").replace(/[ \t]+/g, " ").trim();
  const okLen = str => wechatShortTitleWeight(restore(str)) <= 16;
  if (okLen(s)) return restore(s);

  // 仍超 16（加权）：仅剔除不影响通顺度的口语填充词；宁缺毋滥，压不下则留空（完整标题放视频介绍），绝不硬截半截话
  let cur = s.replace(/[？?：:]+$/g, "");
  if (okLen(cur)) return restore(cur);

  const fillers = ["其实", "到底", "真的", "一下", "非常", "特别", "简直", "超级"];
  for (const w of fillers) {
    if (okLen(cur)) break;
    if (cur.includes(w)) {
      const next = cur.replace(w, "");
      if (wechatShortTitleWeight(restore(next)) >= 6) cur = next;
    }
  }
  if (okLen(cur)) return restore(cur);

  // 仍超 16：尝试去掉原逗号处的空格
  const noGap = restore(cur).replace(/\s+/g, "");
  if (wechatShortTitleWeight(noGap) <= 16) return noGap;

  // 宁可留空把完整标题写进视频介绍，绝不硬截成不通顺的半截话
  return "";
}

function resolveWechatTitleAndDesc(rawTitle, rawBody, tagLine) {
  // 视频号短标题按原意精简到 ≤16 字；视频介绍保留完整标题（如有精简或正文）并隔一行接前 5 个话题
  const fullTitle = String(rawTitle || "").trim();
  const wxShortTitle = buildWechatShortTitle(fullTitle);
  let descBody = String(rawBody || "").trim();
  if (fullTitle && wxShortTitle !== fullTitle && !descBody.includes(fullTitle)) {
    descBody = [fullTitle, descBody].filter(Boolean).join("\n");
  }
  const fullDesc = [descBody, tagLine].filter(Boolean).join("\n\n");
  return { wxShortTitle, fullDesc, usedFallbackToDesc: wxShortTitle !== fullTitle };
}

function computeScheduleForPlatform(baseStr, platKey) {
  const overrideRaw = String(PLATFORM_SCHEDULES[platKey] || "").replace("T", " ").trim().slice(0, 16);
  const om = overrideRaw.match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})$/);
  let dt = null;
  if (om) {
    dt = new Date(Number(om[1]), Number(om[2]) - 1, Number(om[3]), Number(om[4]), Number(om[5]), 0, 0);
    if (!Number.isFinite(dt.getTime())) dt = null;
  }
  if (!dt) {
    const m = String(baseStr || "").match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$/);
    if (!m) return null;
    dt = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), 0, 0);
    if (!Number.isFinite(dt.getTime())) return null;
    // 默认小幅错峰
    const offsetMap = { xhs: 2, dy: -1, wx: -1, bili: -5 };
    dt.setMinutes(dt.getMinutes() + (offsetMap[platKey] || 0));
  }
  if (platKey === "bili") {
    const mins = dt.getMinutes();
    dt.setMinutes(Math.floor(mins / 5) * 5);
  }
  const p2 = n => String(n).padStart(2, "0");
  const datePart = `${dt.getFullYear()}-${p2(dt.getMonth() + 1)}-${p2(dt.getDate())}`;
  const timePart = `${p2(dt.getHours())}:${p2(dt.getMinutes())}`;
  return { date: datePart, time: timePart, full: `${datePart} ${timePart}`, ts: dt.getTime() };
}

async function emitProgress(msg, pct) {
  if (!PROGRESS_PATH) return;
  try {
    await fs.appendFile(PROGRESS_PATH, JSON.stringify({ msg, pct: Math.max(5, Math.min(98, Math.round(pct))) }) + "\n", "utf8");
  } catch (e) {}
}

function isLoginPage(url, bodyText) {
  if (/login|passport|signin/i.test(String(url || ""))) return true;
  if (/扫码登录|短信登录|请先登录|微信扫一扫登录/.test(String(bodyText || "").slice(0, 600))) return true;
  return false;
}

function durationsMatch(actualDur) {
  if (!Number.isFinite(actualDur) || actualDur <= 0 || VIDEO_DURATION == null || VIDEO_DURATION <= 0) return false;
  return Math.abs(actualDur - VIDEO_DURATION) <= 1.8;
}

function addWarning(warnings, msg) {
  const clean = String(msg || "").trim();
  if (clean && !warnings.includes(clean)) warnings.push(clean);
}

// 纯判定函数：便于 Node 单测直接回归校验规则
function evalXhsAudit(snap, opts) {
  const { title, body, tags, cov, enableOriginal, needAiDecl, sched, effectiveSchedFull, covUploaded, covBefore } = opts;
  const missing = [];
  if (title && snap.titleVal !== title) missing.push(`标题不符（当前「${snap.titleVal || "空"}」）`);
  if (body && !snap.descTxt.includes(body.trim())) missing.push("正文缺失");
  const missTags = (tags || []).filter(t => !snap.descTxt.includes(t));
  if (missTags.length) missing.push(`缺话题：${missTags.slice(0, 3).map(t => "#" + t).join(" ")}${missTags.length > 3 ? "等" : ""}`);
  if (cov) {
    if (!snap.hasCover) missing.push("封面未确认设置");
    else if (covUploaded && covBefore && snap.coverSig && snap.coverSig === covBefore) missing.push("封面上传后未变化，请人工眼核");
  }
  if (enableOriginal && !snap.origOn) missing.push("原创声明未开启");
  if (needAiDecl && !snap.declTxt.includes("笔记含AI合成内容")) missing.push("未选「笔记含AI合成内容」");
  if (snap.origModalOpen) missing.push("原创弹窗未关闭");
  if (sched) {
    const targetFull = effectiveSchedFull || sched.full;
    const [tDate, tTime] = String(targetFull).split(" ");
    if (!snap.schedOn) missing.push("定时发布开关未开启");
    else if (!snap.dtVal.includes(tDate) || !snap.dtVal.includes(tTime)) {
      missing.push(`定时时间不符（当前 ${snap.dtVal || "空"}，目标 ${targetFull}）`);
    }
  }
  return { ok: missing.length === 0, missing };
}

function evalDouyinAudit(snap, opts) {
  const { title, body, tags, cov34, cov43, declaration, sched, cov34Uploaded, cov34Before, cov43Uploaded, cov43Before } = opts;
  const missing = [];
  if (title && snap.titleVal !== title) missing.push(`标题不符（当前「${snap.titleVal || "空"}」）`);
  if (body && !snap.descTxt.includes(body.trim())) missing.push("正文缺失");
  const missTags = (tags || []).filter(t => !snap.descTxt.includes(t));
  if (missTags.length) missing.push(`缺话题：${missTags.slice(0, 3).map(t => "#" + t).join(" ")}${missTags.length > 3 ? "等" : ""}`);
  if (cov34) {
    if (!snap.hasCov34) missing.push("竖封面3:4缺失");
    else if (cov34Uploaded && cov34Before && snap.cov34Sig && snap.cov34Sig === cov34Before) missing.push("竖封面3:4上传后未变化，请人工眼核");
  }
  if (cov43) {
    if (!snap.hasCov43) missing.push("横封面4:3缺失");
    else if (cov43Uploaded && cov43Before && snap.cov43Sig && snap.cov43Sig === cov43Before) missing.push("横封面4:3上传后未变化，请人工眼核");
  }
  if (declaration === "personal_opinion" && !snap.declTxt.includes("个人观点")) missing.push("自主声明未选「个人观点或见解」");
  if (declaration === "ai_generated" && !snap.declTxt.includes("AI生成")) missing.push("自主声明未选「内容由AI生成」");
  if (snap.modalOpen) missing.push("页面仍有弹窗未关闭");
  if (sched) {
    if (!snap.schedOn) missing.push("定时发布未勾选");
    else if (!snap.dtVal.includes(sched.date) || !snap.dtVal.includes(sched.time)) {
      missing.push(`定时时间不符（当前 ${snap.dtVal || "空"}，目标 ${sched.full}）`);
    }
  }
  return { ok: missing.length === 0, missing };
}

function evalWechatAudit(snap, opts) {
  const { fullTitle, wxShortTitle, body, tags, cov, hideLocation, enableOriginal, declaration, sched, covUploaded, covBefore } = opts;
  const missing = [];
  if (wxShortTitle && snap.shortTitle !== wxShortTitle) {
    missing.push(`短标题不符（当前「${snap.shortTitle || "空"}」）`);
  } else if (!wxShortTitle && snap.shortTitle) {
    missing.push(`短标题应留空（当前「${snap.shortTitle}」）`);
  }
  if (wxShortTitle && wechatShortTitleWeight(snap.shortTitle) > 16) {
    missing.push("短标题超 16 字加权上限");
  }
  if (fullTitle && wxShortTitle !== fullTitle && !snap.desc.includes(fullTitle)) missing.push("视频介绍缺少完整标题");
  if (body && !snap.desc.includes(body.trim())) missing.push("视频介绍缺少正文");
  const missTags = (tags || []).filter(t => !snap.desc.includes(t));
  if (missTags.length) missing.push(`缺话题：${missTags.slice(0, 3).map(t => "#" + t).join(" ")}${missTags.length > 3 ? "等" : ""}`);
  if (cov) {
    if (!snap.hasCover) missing.push("封面缺失");
    else if (covUploaded && covBefore && snap.coverSig && snap.coverSig === covBefore) missing.push("封面上传后未变化，请人工眼核");
  }
  if (hideLocation && snap.loc && snap.loc !== "不显示位置") missing.push(`位置未隐藏（当前「${snap.loc}」）`);
  if (enableOriginal && !snap.origOn) missing.push("未勾选声明原创");
  if (declaration === "personal_opinion" && snap.annotation !== "个人观点，仅供参考") missing.push(`视频标注未选「个人观点，仅供参考」（当前「${snap.annotation || "空"}」）`);
  if (declaration === "ai_generated" && snap.annotation !== "含AI生成内容") missing.push(`视频标注未选「含AI生成内容」（当前「${snap.annotation || "空"}」）`);
  if (snap.modalOpen) missing.push("页面仍有弹窗未关闭");
  if (sched) {
    if (!snap.radioSched) missing.push("定时发表单选框未选中");
    else if (!snap.dtVal.includes(sched.date) || !snap.dtVal.includes(sched.time)) {
      missing.push(`定时时间不符（当前 ${snap.dtVal || "空"}，目标 ${sched.full}）`);
    }
  }
  return { ok: missing.length === 0, missing };
}

function evalBilibiliAudit(snap, opts) {
  const { title, bio, tags, cov, enableOriginal, declaration, partition, sched, authSelected, covUploaded, covBefore } = opts;
  const missing = [];
  if (title && snap.titleVal !== title) missing.push(`标题不符（当前「${snap.titleVal || "空"}」）`);
  if (snap.tagsList.length === 0) missing.push("标签为空");
  else if (snap.tagsList.length > 10) missing.push(`标签超 10 个（当前 ${snap.tagsList.length}）`);
  else {
    // 无论是否满 10 个，都强制核查前 5 个核心话题（满 10 也不放过核心词缺失）
    const lowerSet = new Set(snap.tagsList.map(t => t.toLowerCase()));
    const checkTags = snap.tagsList.length < 10 ? (tags || []) : (tags || []).slice(0, 5);
    const missTags = checkTags.filter(t => !lowerSet.has(t.toLowerCase()));
    if (missTags.length) missing.push(`缺核心标签：${missTags.slice(0, 3).join("、")}${missTags.length > 3 ? "等" : ""}`);
  }
  if (bio && !snap.bioTxt) missing.push("简介为空");
  if (cov) {
    if (!snap.hasCover) missing.push("封面缺失");
    else if (covUploaded && covBefore && snap.coverSig && snap.coverSig === covBefore) missing.push("封面上传后未变化，请人工眼核");
  }
  if (declaration === "personal_opinion" && !snap.declVal.includes("个人观点")) missing.push(`创作声明未选「个人观点，仅供参考」（当前「${snap.declVal || "空"}」）`);
  if (declaration === "ai_generated" && !snap.declVal.includes("AI生成")) missing.push(`创作声明未选「含AI生成内容」（当前「${snap.declVal || "空"}」）`);
  // authSelected === null（未读到授权选项）一律按未确认拦截，绝不静默放行
  if (enableOriginal && authSelected !== true) {
    missing.push(authSelected === false ? "未勾选「内容为自制：未经作者允许，禁止转载」" : "未能确认「内容为自制：未经作者允许，禁止转载」状态");
  }
  if (partition && !snap.partTxt.includes(partition)) missing.push(`分区不符（当前「${snap.partTxt || "空"}」，目标「${partition}」）`);
  if (snap.modalOpen) missing.push("页面仍有弹窗未关闭");
  if (sched) {
    const joined = snap.schedVals.join(" ");
    if (!snap.swOn) missing.push("定时发布开关未开启");
    else if (!joined.includes(sched.date) || !joined.includes(sched.time)) {
      missing.push(`定时时间不符（当前 ${joined || "空"}，目标 ${sched.full}）`);
    }
  }
  return { ok: missing.length === 0, missing };
}

async function isSubmitBtnReady(page, exactLabel, inShadow = false) {
  return await page.evaluate(({ lbl, useShadow }) => {
    function find(root) {
      for (const b of root.querySelectorAll("button")) {
        const txt = (b.innerText || "").replace(/\s+/g, "").trim();
        if (txt !== lbl) continue;
        const r = b.getBoundingClientRect();
        if (r.width <= 10 || r.height <= 10) continue;
        const dis = b.disabled || b.getAttribute("aria-disabled") === "true" || /disabled/i.test(String(b.className || ""));
        return !dis;
      }
      if (useShadow) {
        for (const el of root.querySelectorAll("*")) {
          if (el.shadowRoot) {
            const hit = find(el.shadowRoot);
            if (hit !== null) return hit;
          }
        }
      }
      return null;
    }
    return Boolean(find(document));
  }, { lbl: exactLabel, useShadow: inShadow });
}

// 老板硬规：不论「停在发布前」还是「自动提交定时」，结束/点击发布按钮前都必须全量回读核对页面所有字段
async function verifyXhsPage(page, opts) {
  const snap = await page.evaluate(() => {
    const titleVal = (document.querySelector('input[placeholder="填写标题会有更多赞哦"]')?.value || "").trim();
    const descTxt = (document.querySelector(".tiptap.ProseMirror")?.innerText || "").trim();
    const origOn = [...document.querySelectorAll("span,div")].find(e => e.children.length === 0 && (e.innerText || "").trim() === "原创声明")?.closest(".custom-switch-card")?.querySelector("input[type=checkbox]")?.checked === true;
    const declTxt = (document.querySelector(".declaration-control")?.innerText || "").trim();
    const schedOn = [...document.querySelectorAll("span,div")].find(e => e.children.length === 0 && (e.innerText || "").trim() === "定时发布" && !e.closest("button"))?.closest(".custom-switch-card")?.querySelector("input[type=checkbox]")?.checked === true;
    const dtVal = [...document.querySelectorAll("input.d-text")].find(e => /^\d{4}-\d{2}-\d{2}/.test(e.value || ""))?.value || "";
    const covImg = [...document.querySelectorAll("div.default img, [class*=ai-cover-layout] img, [class*=cover-preview] img, [class*=cover] img")]
      .find(img => {
        const r = img.getBoundingClientRect();
        return r.width >= 40 && r.height >= 40 && Boolean(img.src) && img.naturalWidth > 0;
      });
    const covBgEl = [...document.querySelectorAll("div.default, [class*=ai-cover-layout], [class*=cover-preview]")]
      .find(el => {
        const bg = getComputedStyle(el).backgroundImage;
        return bg && bg !== "none" && !bg.includes("gradient");
      });
    const coverSig = covImg ? covImg.src : (covBgEl ? getComputedStyle(covBgEl).backgroundImage : "");
    const origModalOpen = Boolean(document.querySelector(".originalContainer"));
    const uploadDone = /重新上传|检测为/.test(document.body?.innerText || "");
    return { titleVal, descTxt, origOn, declTxt, schedOn, dtVal, hasCover: Boolean(covImg || covBgEl), coverSig, origModalOpen, uploadDone };
  });
  return { ...evalXhsAudit(snap, opts), snap };
}

async function verifyDouyinPage(page, opts) {
  const snap = await page.evaluate(() => {
    const titleVal = (document.querySelector('input[placeholder="填写作品标题，为作品获得更多流量"]')?.value || "").trim();
    const descTxt = (document.querySelector('[contenteditable="true"].editor-kit-container')?.innerText || "").replace(/\u200b/g, "").trim();
    const schedOn = [...document.querySelectorAll("label")].find(l => (l.innerText || "").trim() === "定时发布")?.getAttribute("data-checked") === "true";
    const dtVal = (document.querySelector('input[placeholder="日期和时间"]')?.value || "").trim();
    const declLbl = [...document.querySelectorAll("div,span")].find(e => e.children.length === 0 && (e.innerText || "").trim() === "自主声明");
    const declTxt = (declLbl?.parentElement?.parentElement?.innerText || "").replace(/\s+/g, " ").trim();
    const readSlot = (lblTxt) => {
      const el = [...document.querySelectorAll("*")].find(e => e.children.length === 0 && (e.innerText || "").trim() === lblTxt);
      const box = el?.parentElement?.parentElement || el?.parentElement;
      const img = box?.querySelector("img");
      return img && img.src && img.naturalWidth > 0 ? img.src : "";
    };
    const cov34Sig = readSlot("竖封面3:4");
    const cov43Sig = readSlot("横封面4:3");
    const modalOpen = [...document.querySelectorAll("[role=dialog], .semi-modal")].some(d => {
      const r = d.getBoundingClientRect();
      const st = getComputedStyle(d);
      return r.width > 0 && r.height > 0 && st.display !== "none" && st.visibility !== "hidden" && st.opacity !== "0";
    });
    const uploadDone = /重新上传/.test(document.body?.innerText || "");
    return { titleVal, descTxt, schedOn, dtVal, declTxt, hasCov34: Boolean(cov34Sig), cov34Sig, hasCov43: Boolean(cov43Sig), cov43Sig, modalOpen, uploadDone };
  });
  return { ...evalDouyinAudit(snap, opts), snap };
}

async function verifyWechatPage(page, opts) {
  const snap = await page.evaluate(() => {
    const res = {
      shortTitle: "",
      desc: "",
      loc: "",
      origOn: false,
      annotation: "",
      radioSched: false,
      dtVal: "",
      hasCover: false,
      coverSig: "",
      modalOpen: false,
    };
    function walk(r) {
      if (!r) return;
      const stEl = r.querySelector('input[placeholder="填写短标题有机会获得更多流量"]');
      if (stEl) res.shortTitle = (stEl.value || "").trim();
      const descEl = r.querySelector('.input-editor, [contenteditable="true"]');
      if (descEl) {
        const dTxt = (descEl.innerText || "").trim();
        if (dTxt.length > res.desc.length) res.desc = dTxt;
      }
      const pos = r.querySelector(".position-display");
      if (pos) res.loc = (pos.innerText || "").trim();
      const dt = r.querySelector('input[placeholder="请选择发表时间"]');
      if (dt) res.dtVal = (dt.value || "").trim();
      for (const el of r.querySelectorAll("input[type=radio]")) {
        if (((el.closest("label, div")?.innerText || "").trim() === "定时") && el.checked) res.radioSched = true;
      }
      for (const el of r.querySelectorAll("input[type=checkbox]")) {
        const box = el.closest(".declare-original-checkbox, .common-checkbox, label, .form-item-content") || el.parentElement?.parentElement;
        const txt = (box?.innerText || "").replace(/\s+/g, " ");
        if ((txt.includes("声明后") || txt.includes("声明原创") || txt.includes("原创标记")) && el.checked) res.origOn = true;
      }
      for (const el of r.querySelectorAll("span, div")) {
        const tx = (el.innerText || "").trim();
        if (el.children.length === 0 && /^(个人观点，仅供参考|含AI生成内容|选择视频标注|无需标注)$/.test(tx)) {
          if (el.getBoundingClientRect().width > 0) res.annotation = tx;
        }
      }
      for (const img of r.querySelectorAll("img.cover-img-vertical, img.vertical-img-size")) {
        if (img.src && img.naturalWidth > 0) {
          res.hasCover = true;
          res.coverSig = img.src;
        }
      }
      for (const el of r.querySelectorAll(".weui-desktop-dialog__wrp, .original-proto-wrapper")) {
        const cls = String(el.className || "");
        if (/fade-leave/i.test(cls)) continue;
        const rect = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        if (rect.width > 0 && rect.height > 0 && cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0") {
          res.modalOpen = true;
        }
      }
      for (const x of r.querySelectorAll("*")) if (x.shadowRoot) walk(x.shadowRoot);
    }
    walk(document);
    return res;
  });
  return { ...evalWechatAudit(snap, opts), snap };
}

async function verifyBilibiliPage(page, opts) {
  const { enableOriginal } = opts;
  let authSelected = null;
  if (enableOriginal) {
    authSelected = await page.evaluate(() => {
      const node = [...document.querySelectorAll(".auth-content .option-text, .bcc-select-list-wrap span")].find(e => (e.innerText || "").includes("内容为自制：未经作者允许，禁止转载"));
      if (!node) return null;
      return /selected/i.test(String(node.className || "")) || /selected/i.test(String(node.parentElement?.className || ""));
    });
    if (authSelected === null) {
      try {
        await page.evaluate(() => {
          const inp = document.querySelector('input[placeholder="请选择符合您视频内容的创作声明"]');
          if (inp) inp.scrollIntoView({ block: "center" });
        });
        await page.click('input[placeholder="请选择符合您视频内容的创作声明"]');
        await page.waitForTimeout(350);
        authSelected = await page.evaluate(() => {
          const node = [...document.querySelectorAll(".auth-content .option-text, .bcc-select-list-wrap span")].find(e => (e.innerText || "").includes("内容为自制：未经作者允许，禁止转载"));
          if (!node) return null;
          return /selected/i.test(String(node.className || "")) || /selected/i.test(String(node.parentElement?.className || ""));
        });
        await page.evaluate(() => {
          const lbl = [...document.querySelectorAll(".creation-statement-container label, .creation-statement-container span, .creation-statement-container p")]
            .find(e => e.children.length === 0 && (e.innerText || "").includes("创作声明"));
          if (lbl) lbl.click();
          else document.querySelector('input[placeholder="请选择符合您视频内容的创作声明"]')?.click();
        });
        await page.waitForTimeout(200);
      } catch (e) {}
    }
  }
  const snap = await page.evaluate(() => {
    const titleVal = (document.querySelector('input[placeholder="请输入稿件标题"]')?.value || "").trim();
    const tagsList = [...document.querySelectorAll(".label-item-v2-container")]
      .map(e => (e.innerText || "").replace(/[×✕\s]+/g, "").trim())
      .filter(Boolean);
    const bioTxt = (document.querySelector(".ql-editor")?.innerText || "").trim();
    const coverEmpty = Boolean(document.querySelector(".cover-empty"));
    const covBgEl = [...document.querySelectorAll(".cover-img")].find(el => {
      const bg = getComputedStyle(el).backgroundImage;
      return Boolean(bg && bg !== "none" && !bg.includes("gradient"));
    });
    const covImgEl = [...document.querySelectorAll(".cover-preview img, .cover-wrap img, [class*=cover] img")]
      .find(img => img.getBoundingClientRect().width > 30 && img.naturalWidth > 0);
    const coverSig = covBgEl ? getComputedStyle(covBgEl).backgroundImage : (covImgEl ? covImgEl.src : "");
    const declVal = (document.querySelector('input[placeholder="请选择符合您视频内容的创作声明"]')?.value || "").trim();
    const partTxt = (document.querySelector(".video-human-type .selector-container")?.innerText || "").replace(/\s+/g, " ").trim();
    const swOn = Boolean(document.querySelector(".time-switch-wrp .switch-container-active"));
    const schedVals = [...document.querySelectorAll(".time-picker p, .time-picker span, .time-container input")]
      .map(e => ((e.value !== undefined ? e.value : e.innerText) || "").trim())
      .filter(s => /^\d{2}:\d{2}$/.test(s) || /^\d{4}-\d{2}-\d{2}$/.test(s));
    const uploadDone = /上传完成/.test(document.body?.innerText || "");
    const modalOpen = [...document.querySelectorAll(".bcc-dialog__wrapper, .cover-modal")].some(d => {
      const r = d.getBoundingClientRect();
      const cs = getComputedStyle(d);
      return r.width > 0 && r.height > 0 && cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
    });
    return { titleVal, tagsList, bioTxt, coverEmpty, hasCover: !coverEmpty && Boolean(covBgEl || covImgEl), coverSig, declVal, partTxt, swOn, schedVals, uploadDone, modalOpen };
  });
  return { ...evalBilibiliAudit(snap, { ...opts, authSelected }), snap };
}

async function waitUntil(fn, timeoutMs = 180000, stepMs = 1200) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const val = await fn();
      if (val) return val;
    } catch (e) {}
    await new Promise(r => setTimeout(r, stepMs));
  }
  return null;
}

// 老板规定：加载 10 秒找不到上传框/发布表单就自动刷新页面，最多试 2 次；仍失败就跳过
async function loadPublishReady(page, publishUrl, checkFn, label, maxAttempts = 2, waitMs = 10000) {
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    if (attempt > 1) {
      await emitProgress(`${label}未加载出上传框，刷新重试（${attempt}/${maxAttempts}）…`, 22);
      await page.goto(publishUrl, { timeout: 30000, waitUntil: "domcontentloaded" }).catch(() => {});
    }
    const found = await waitUntil(checkFn, waitMs, 800);
    if (found) return found;
  }
  return null;
}

async function setReactControlledInput(page, selector, value) {
  const ok = await page.evaluate(({ sel, val }) => {
    const el = document.querySelector(sel);
    if (!el) return false;
    el.focus();
    const proto = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
    if (proto && proto.set) proto.set.call(el, val);
    else el.value = val;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", bubbles: true }));
    el.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", bubbles: true }));
    el.blur();
    return el.value;
  }, { sel: selector, val: value });
  return ok;
}

async function safeSetTextInRichEditor(page, clickAction, body, tags, pickTopicFn) {
  await clickAction();
  await page.waitForTimeout(250);
  if (body) {
    await page.keyboard.insertText(body);
    if (tags.length) {
      await page.keyboard.press("Enter");
      await page.waitForTimeout(150);
    }
  }
  for (const tag of tags) {
    await page.keyboard.type("#" + tag);
    await page.waitForTimeout(800);
    if (pickTopicFn) {
      const ok = await pickTopicFn();
      if (!ok) await page.keyboard.type(" ");
    } else {
      await page.keyboard.press("Enter");
    }
    await page.waitForTimeout(250);
  }
}

async function prefillXhs(page) {
  const warnings = [];
  let reusedVideo = false;
  const curUrl = await page.url();
  if (!PLAT_META.xhs.isPublishUrl(curUrl)) {
    await page.goto(PLAT_META.xhs.publishUrl, { timeout: 30000, waitUntil: "domcontentloaded" }).catch(() => {});
  }
  const initInfo = await loadPublishReady(page, PLAT_META.xhs.publishUrl, async () => {
    const info = await page.evaluate(() => ({
      url: location.href,
      txt: (document.body?.innerText || "").slice(0, 1200),
      account: (document.body?.innerText || "").match(/创作服务平台\s+([^\s\n]+)/)?.[1] || "",
      titleVal: document.querySelector('input[placeholder="填写标题会有更多赞哦"]')?.value || "",
      descTxt: (document.querySelector(".tiptap.ProseMirror")?.innerText || "").trim(),
      vidDur: document.querySelector("video")?.duration || 0,
      hasReupload: /重新上传/.test(document.body?.innerText || ""),
      hasUploadInput: Boolean(document.querySelector('input.upload-input, input[type="file"][accept*="video"], input[type="file"][accept*="mp4"]')),
    }));
    if (isLoginPage(info.url, info.txt) || info.hasUploadInput || info.titleVal.trim() !== "" || info.hasReupload) return info;
    return null;
  }, "小红书", 2, 10000);
  if (!initInfo) {
    throw new Error("小红书连续刷新 2 次仍未加载出上传入口，已跳过");
  }
  if (isLoginPage(initInfo.url, initInfo.txt)) {
    return { status: "login_required", account: "", warnings, message: "小红书登录已过期，请在 ego lite 重新登录" };
  }
  const hasDraft = initInfo.titleVal.trim() !== "" || initInfo.descTxt !== "";
  if (hasDraft && !FORCE_REPLACE) {
    return { status: "draft_exists", account: initInfo.account, warnings, message: "小红书发布页已有未提交内容，已跳过防覆盖" };
  }
  let reusedFromDraftBox = false;
  if (initInfo.hasReupload && durationsMatch(initInfo.vidDur)) {
    reusedVideo = true;
  } else if (initInfo.hasReupload && !FORCE_REPLACE) {
    return { status: "draft_exists", account: initInfo.account, warnings, message: "小红书发布页已有其他视频，已跳过防覆盖" };
  } else if (!initInfo.hasReupload) {
    // 老板规定：小红书先查草稿箱，有同名/同时长草稿直接「编辑」复用核对，绝不新建重复上传（多条重复时优先选较早那条）
    // 关键防竞态：上传框有时比右上角「草稿箱(N)」早渲染，先等 .header-draft 稳定出现再判断
    const drawerAlreadyOpen = await page.evaluate(() => Boolean(document.querySelector(".d-drawer")));
    if (!drawerAlreadyOpen) {
      const draftBoxInfo = await waitUntil(async () => await page.evaluate(() => {
        const btn = document.querySelector(".header-draft") || [...document.querySelectorAll("button,div,span,a")].find(e =>
          /草稿箱\(\d+\)/.test((e.innerText || "").trim()) && e.getBoundingClientRect().width > 0
        );
        if (!btn) return null;
        const txt = (btn.innerText || "").trim();
        const r = btn.getBoundingClientRect();
        return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2), txt, hasItems: /[1-9]/.test(txt) };
      }), 3500, 350);
      if (draftBoxInfo && draftBoxInfo.hasItems) {
        await page.mouse.click(draftBoxInfo.x, draftBoxInfo.y, { label: "open XHS draft box" });
      }
    }
    const drawerReady = await waitUntil(async () => {
      const ok = await page.evaluate(() => Boolean(document.querySelector(".d-drawer") && /视频笔记\(\d+\)/.test(document.querySelector(".d-drawer")?.innerText || "")));
      return ok ? true : null;
    }, 5000, 350);
    if (drawerReady) {
      const targetNorm = String(TITLE || "").replace(/[\s,，｜|!！?？：:]+/g, "").toLowerCase();
      const matchEdit = await page.evaluate(({ tNorm, targetDur }) => {
        const norm = s => String(s || "").replace(/[\s,，｜|!！?？：:]+/g, "").toLowerCase();
        const parseDur = s => {
          const m = String(s || "").match(/(\d+):(\d{2})/);
          return m ? Number(m[1]) * 60 + Number(m[2]) : null;
        };
        const parseSavedAt = s => {
          const m = String(s || "").match(/保存于\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})/);
          return m ? m[1] : "9999-99-99 99:99:99";
        };
        const scope = document.querySelector(".d-drawer") || document;
        const editBtns = [...scope.querySelectorAll("button,div,span,a")].filter(e =>
          e.children.length === 0 && (e.innerText || "").trim() === "编辑" && e.getBoundingClientRect().width > 0
        );
        const matches = [];
        for (const eb of editBtns) {
          let card = eb.parentElement;
          for (let up = 0; up < 6 && card; up++) {
            const txt = (card.innerText || "").replace(/\s+/g, " ").trim();
            if (txt.includes("保存于")) break;
            card = card.parentElement;
          }
          const cardTxt = (card?.innerText || "").replace(/\s+/g, " ").trim();
          const cNorm = norm(cardTxt);
          const dur = parseDur(cardTxt);
          const titleHit = tNorm && (cNorm.includes(tNorm) || (tNorm.length >= 6 && cNorm.includes(tNorm.slice(0, 6))));
          const durHit = targetDur != null && targetDur > 0 && dur != null && Math.abs(dur - targetDur) <= 2.5;
          if (titleHit || durHit) {
            const r = eb.getBoundingClientRect();
            matches.push({ x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2), savedAt: parseSavedAt(cardTxt) });
          }
        }
        if (!matches.length) return null;
        // 多条匹配时优先编辑保存时间较早的那条
        matches.sort((a, b) => a.savedAt.localeCompare(b.savedAt));
        return matches[0];
      }, { tNorm: targetNorm, targetDur: VIDEO_DURATION });
      if (matchEdit) {
        await page.mouse.click(matchEdit.x, matchEdit.y, { label: "edit matched XHS draft" });
        const editedReady = await waitUntil(async () => {
          return await page.evaluate(() => !!document.querySelector('input[placeholder="填写标题会有更多赞哦"]'));
        }, 15000, 500);
        if (!editedReady) {
          return { status: "draft_exists", account: initInfo.account, warnings, message: `草稿箱已找到同名草稿（${matchEdit.savedAt}），未能打开编辑页，已拦截防重复新建` };
        }
        reusedVideo = true;
        reusedFromDraftBox = true;
        await page.waitForTimeout(800);
      } else {
        await page.keyboard.press("Escape").catch(() => {});
        await page.waitForTimeout(300);
      }
    }
    if (!reusedVideo) {
      if (!VIDEO_PATH) throw new Error("缺少成片 MP4 路径");
      const uploadSel = await page.evaluate(() => {
        if (document.querySelector("input.upload-input")) return "input.upload-input";
        if (document.querySelector('input[type="file"][accept*="video"]')) return 'input[type="file"][accept*="video"] >> nth=0';
        if (document.querySelector('input[type="file"][accept*="mp4"]')) return 'input[type="file"][accept*="mp4"] >> nth=0';
        return 'input[type="file"] >> nth=0';
      });
      await page.setInputFiles(uploadSel, [VIDEO_PATH]);
      // 不死等上传进度条走完：标题输入框出现即可先行填表（提单前再确认上传完成）
      const ready = await waitUntil(async () => {
        return await page.evaluate(() => !!document.querySelector('input[placeholder="填写标题会有更多赞哦"]'));
      }, 60000, 800);
      if (!ready) throw new Error("等待小红书编辑表单出现超时");
      await page.waitForTimeout(800);
    }
  }

  // 1. 核对并补齐标题 + 话题（小红书 ≤10 个；复用草稿时不重复输入已有内容）
  const curXhsTitle = await page.evaluate(() => (document.querySelector('input[placeholder="填写标题会有更多赞哦"]')?.value || "").trim());
  if (curXhsTitle !== TITLE) {
    await page.fill('input[placeholder="填写标题会有更多赞哦"]', TITLE);
  }
  if (TITLE.length > 20) warnings.push(`标题 ${TITLE.length} 字超小红书 20 字建议`);
  const xhsTags = TAGS.slice(0, 10);
  const curXhsDesc = await page.evaluate(() => (document.querySelector(".tiptap.ProseMirror")?.innerText || "").trim());
  const missingBody = BODY && !curXhsDesc.includes(BODY.trim()) ? BODY : "";
  const missingTags = xhsTags.filter(t => !curXhsDesc.includes(t));
  if (missingBody || missingTags.length) {
    await page.evaluate(() => {
      const ed = document.querySelector(".tiptap.ProseMirror");
      if (ed) ed.scrollIntoView({ block: "center" });
    });
    await page.waitForTimeout(250);
    await safeSetTextInRichEditor(
      page,
      async () => {
        const pt = await page.evaluate(() => {
          const ed = document.querySelector(".tiptap.ProseMirror");
          if (!ed) return null;
          ed.scrollIntoView({ block: "center" });
          const r = ed.getBoundingClientRect();
          return { x: Math.round(r.x + Math.min(80, r.width / 2)), y: Math.round(r.y + Math.min(24, r.height / 2)) };
        });
        if (pt) await page.mouse.click(pt.x, pt.y, { label: "focus XHS rich editor" });
        else await page.click(".tiptap.ProseMirror");
      },
      missingBody,
      missingTags,
      async () => await page.evaluate(() => {
        const pop = document.querySelector("#creator-editor-topic-container, .topic-container, [class*=topic-list], .tippy-content, .d-popover");
        const first = pop ? pop.querySelector(".item, li, [class*=topic-item]") : null;
        if (first) { first.click(); return true; }
        return false;
      }),
    );
  }

  // 2. 封面（3:4）— 上传前快照封面图，上传后核对确实变化
  const cov = COV_34 || COV_169;
  let xhsCovBefore = "";
  let xhsCovUploaded = false;
  if (cov) {
    try {
      xhsCovBefore = await page.evaluate(() => {
        const covImg = [...document.querySelectorAll("div.default img, [class*=ai-cover-layout] img, [class*=cover-preview] img, [class*=cover] img")]
          .find(img => { const r = img.getBoundingClientRect(); return r.width >= 40 && r.height >= 40 && Boolean(img.src) && img.naturalWidth > 0; });
        const covBgEl = [...document.querySelectorAll("div.default, [class*=ai-cover-layout], [class*=cover-preview]")]
          .find(el => { const bg = getComputedStyle(el).backgroundImage; return bg && bg !== "none" && !bg.includes("gradient"); });
        return covImg ? covImg.src : (covBgEl ? getComputedStyle(covBgEl).backgroundImage : "");
      });
      const scrolled = await page.evaluate(() => {
        for (const el of document.querySelectorAll("div.default, [class*=ai-cover-layout], [class*=cover-preview]")) {
          const r = el.getBoundingClientRect();
          if (r.width >= 60 && r.width <= 220 && r.height >= 80 && r.height <= 260) {
            el.scrollIntoView({ block: "center" });
            return true;
          }
        }
        return false;
      });
      await page.waitForTimeout(300);
      const thumb = scrolled ? await page.evaluate(() => {
        for (const el of document.querySelectorAll("div.default, [class*=ai-cover-layout], [class*=cover-preview]")) {
          const r = el.getBoundingClientRect();
          if (r.width >= 60 && r.width <= 220 && r.height >= 80 && r.height <= 260 && r.y > 0 && r.y < window.innerHeight) {
            return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) };
          }
        }
        return null;
      }) : null;
      if (thumb) {
        await page.mouse.move(thumb.x, thumb.y, { label: "hover XHS cover thumbnail" });
        await page.waitForTimeout(450);
        await page.mouse.click(thumb.x, thumb.y, { label: "open XHS cover editor" });
        await page.waitForTimeout(900);
      }
      const hasEd = await page.evaluate(() => {
        return !![...document.querySelectorAll("button,div,span")].find(x => x.children.length === 0 && (x.innerText || "").trim() === "编辑封面" && x.getBoundingClientRect().width > 0);
      });
      if (hasEd) {
        await page.click('text="编辑封面" >> nth=0');
        await page.waitForTimeout(1100);
      }
      if (await page.evaluate(() => !!document.querySelector('input[aria-label="上传封面图片"]'))) {
        await page.setInputFiles('input[aria-label="上传封面图片"]', [cov]);
        xhsCovUploaded = true;
        await page.waitForTimeout(1800);
        assertSafeActionLabel("完成");
        await page.click('loc=role:button[name="完成"]');
        await page.waitForTimeout(1000);
      } else {
        warnings.push("未定位到封面上传框，请手动上传 3:4 封面");
      }
    } catch (e) {
      warnings.push("封面自动上传未完成，请手动核对");
    }
  }

  // 3. 原创声明开关（点可见 switch，全局匹配原创须知弹窗）
  if (ENABLE_ORIGINAL) {
    try {
      const origRes = await page.evaluate(() => {
        const lbl = [...document.querySelectorAll("span,div")].find(e => e.children.length === 0 && (e.innerText || "").trim() === "原创声明");
        const card = lbl?.closest(".custom-switch-card");
        const cb = card?.querySelector("input[type=checkbox]");
        if (!card || !cb) return "missing";
        if (cb.checked) return "already";
        card.scrollIntoView({ block: "center" });
        const sw = card.querySelector(".d-switch-simulator, .d-switch, label") || cb;
        sw.click();
        return "clicked";
      });
      if (origRes === "clicked") {
        // 等小红书原创声明弹窗 (.originalContainer) 真正出现
        const modalSeen = await waitUntil(async () => {
          return await page.evaluate(() => Boolean(document.querySelector(".originalContainer")));
        }, 5000, 300);
        if (modalSeen) {
          // 真实点击 .d-checkbox-simulator 方框（Vue 自定义组件不响应隐藏 input.click）
          const cbPt = await page.evaluate(() => {
            const sim = document.querySelector(".originalContainer .d-checkbox-simulator");
            if (!sim) return null;
            if (sim.className.includes("checked") && !sim.className.includes("unchecked")) return { already: true };
            const r = sim.getBoundingClientRect();
            return r.width > 0 ? { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) } : null;
          });
          if (cbPt && !cbPt.already) {
            await page.mouse.click(cbPt.x, cbPt.y, { label: "check XHS original agreement" });
            await page.waitForTimeout(350);
          }
          // 等「声明原创」按钮解除 disabled 并真实点击
          const btnPt = await waitUntil(async () => await page.evaluate(() => {
            const node = [...document.querySelectorAll(".originalContainer .circle-button-content, .originalContainer button")]
              .find(e => (e.innerText || "").trim() === "声明原创");
            const btn = node ? (node.closest("button") || node) : null;
            if (!btn || btn.disabled || /disabled/i.test(String(btn.className || ""))) return null;
            const r = btn.getBoundingClientRect();
            return r.width > 20 ? { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) } : null;
          }), 4000, 200);
          if (btnPt) {
            assertSafeActionLabel("声明原创");
            await page.mouse.click(btnPt.x, btnPt.y, { label: "confirm XHS original" });
          }
          await waitUntil(async () => await page.evaluate(() => !document.querySelector(".originalContainer")), 5000, 300);
          await page.waitForTimeout(400);
        }
      }
      const origAfter = await page.evaluate(() => {
        const lbl = [...document.querySelectorAll("span,div")].find(e => e.children.length === 0 && (e.innerText || "").trim() === "原创声明");
        return lbl?.closest(".custom-switch-card")?.querySelector("input[type=checkbox]")?.checked ?? false;
      });
      if (origRes === "missing" || !origAfter) warnings.push("原创声明未能确认开启，请手动核对");
    } catch (e) {
      warnings.push("原创声明未能自动开启，请手动核对");
    }
  }

  // 4. 内容类型声明（笔记含AI合成内容）
  if (XHS_AI_NOTE || DECLARATION === "ai_generated") {
    try {
      const curDecl = await page.evaluate(() => document.querySelector(".declaration-control")?.innerText?.trim() || "");
      if (!curDecl.includes("笔记含AI合成内容")) {
        await page.evaluate(() => document.querySelector(".declaration-control")?.scrollIntoView({ block: "center" }));
        await page.waitForTimeout(300);
        await page.click('text="添加内容类型声明" >> nth=0');
        await page.waitForTimeout(700);
        const opt = await page.evaluate(() => {
          const hits = [...document.querySelectorAll("div,span,li,p")].filter(e => e.children.length === 0 && (e.innerText || "").trim() === "笔记含AI合成内容" && e.getBoundingClientRect().width > 0);
          return hits.length ? hits[hits.length - 1].getBoundingClientRect().toJSON() : null;
        });
        if (opt) {
          await page.mouse.click(Math.round(opt.x + opt.width / 2), Math.round(opt.y + opt.height / 2), { label: "select XHS AI synthesis declaration" });
          await page.waitForTimeout(500);
        }
        const declAfter = await page.evaluate(() => document.querySelector(".declaration-control")?.innerText?.trim() || "");
        if (!declAfter.includes("笔记含AI合成内容")) warnings.push("未选中「笔记含AI合成内容」，请手动选择");
      }
    } catch (e) {
      warnings.push("内容类型声明未自动选中，请手动核对");
    }
  }

  // 5. 定时发布（兼容小红书 <1 小时自动顺延至约 1 小时后，绝不误报警告）
  const sched = computeScheduleForPlatform(SCHEDULE_AT, "xhs");
  let effectiveXhsSchedFull = sched ? sched.full : "";
  let xhsPlatformAdjusted = false;
  if (sched) {
    try {
      const swState = await page.evaluate(() => {
        const lbl = [...document.querySelectorAll("span,div")].find(e => e.children.length === 0 && (e.innerText || "").trim() === "定时发布" && !e.closest("button"));
        const card = lbl?.closest(".custom-switch-card");
        const cb = card?.querySelector("input[type=checkbox]");
        if (!card || !cb) return "missing";
        if (!cb.checked) {
          card.scrollIntoView({ block: "center" });
          (card.querySelector(".d-switch-simulator, .d-switch, label") || cb).click();
        }
        return "ok";
      });
      await page.waitForTimeout(700);
      if (swState === "ok") {
        const dtScrolled = await page.evaluate(() => {
          const el = [...document.querySelectorAll("input.d-text")].find(e => /^\d{4}-\d{2}-\d{2}/.test(e.value || ""));
          if (!el) return false;
          el.scrollIntoView({ block: "center" });
          return true;
        });
        await page.waitForTimeout(300);
        const dtRect = dtScrolled ? await page.evaluate(() => {
          const el = [...document.querySelectorAll("input.d-text")].find(e => /^\d{4}-\d{2}-\d{2}/.test(e.value || ""));
          if (!el) return null;
          const b = el.getBoundingClientRect();
          return { x: Math.round(b.x + b.width / 2), y: Math.round(b.y + b.height / 2) };
        }) : null;
        if (dtRect) {
          await page.mouse.click(dtRect.x, dtRect.y, { label: "focus XHS schedule input" });
          await page.waitForTimeout(300);
          await page.keyboard.press("ControlOrMeta+a");
          await page.keyboard.type(sched.full);
          await page.keyboard.press("Enter");
          await page.waitForTimeout(400);
          await page.keyboard.press("Escape").catch(() => {});
          await page.waitForTimeout(300);
        }
        const dtAfter = await page.evaluate(() => [...document.querySelectorAll("input.d-text")].find(e => /^\d{4}-\d{2}-\d{2}/.test(e.value || ""))?.value || "");
        const parseLocalMs = s => {
          const m = String(s || "").match(/(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2})/);
          return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5])).getTime() : NaN;
        };
        const afterMs = parseLocalMs(dtAfter);
        const diffTargetMin = Number.isFinite(afterMs) ? (afterMs - sched.ts) / 60000 : NaN;
        const leadNowMin = Number.isFinite(afterMs) ? (afterMs - Date.now()) / 60000 : NaN;
        const autoDelayedByPlatform = Number.isFinite(afterMs) && diffTargetMin >= 0 && diffTargetMin <= 75 && leadNowMin >= 50 && leadNowMin <= 80;
        if (dtAfter.includes(sched.time)) {
          effectiveXhsSchedFull = sched.full;
        } else if (autoDelayedByPlatform) {
          const m = dtAfter.match(/(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})/);
          if (m) {
            effectiveXhsSchedFull = `${m[1]} ${m[2]}`;
            xhsPlatformAdjusted = true;
          }
        } else {
          warnings.push(`小红书定时时间待核对（当前 ${dtAfter || "空"}，目标 ${sched.full}）`);
        }
      } else {
        warnings.push("未找到小红书定时发布开关，请手动开启");
      }
    } catch (e) {
      warnings.push(`小红书定时设置未完成（目标 ${sched.full}）`);
    }
  }

  // 结束前/点击定时发布前：强制全量回读核对整页信息（停在发布前与自动提交定时共用同一道关卡）
  const xhsAuditOpts = {
    title: TITLE,
    body: BODY,
    tags: xhsTags,
    cov,
    covUploaded: xhsCovUploaded,
    covBefore: xhsCovBefore,
    enableOriginal: ENABLE_ORIGINAL,
    needAiDecl: XHS_AI_NOTE || DECLARATION === "ai_generated",
    sched,
    effectiveSchedFull: effectiveXhsSchedFull,
  };
  const xhsAudit = await verifyXhsPage(page, xhsAuditOpts);
  for (const m of xhsAudit.missing) addWarning(warnings, `小红书${m}`);

  if (AUTO_SUBMIT && sched && warnings.length === 0) {
    try {
      const uploadedReady = await waitUntil(async () => await page.evaluate(() => /重新上传|检测为/.test(document.body?.innerText || "")), 180000, 1500);
      if (!uploadedReady) {
        addWarning(warnings, "小红书视频仍在上传中，未自动提交");
      } else {
        const finalAudit = await verifyXhsPage(page, xhsAuditOpts);
        const btnReady = await isSubmitBtnReady(page, "定时发布", false);
        if (finalAudit.ok && btnReady) {
          assertSafeActionLabel("定时发布", true);
          await page.click('loc=role:button[name="定时发布"]');
          await page.waitForTimeout(4500);
          const pubUrl = await page.url();
          const bodyTxt = await page.evaluate(() => (document.body?.innerText || "").slice(0, 600));
          if (/publish\/success/i.test(pubUrl) || /发布成功/.test(bodyTxt)) {
            return {
              status: "scheduled",
              scheduled_at: effectiveXhsSchedFull,
              account: initInfo.account,
              video_reused: reusedVideo,
              warnings,
              message: `已通过全项核对并自动提交定时发布（${effectiveXhsSchedFull}）`,
            };
          }
          addWarning(warnings, "已点击小红书定时发布，但未检测到成功页，请核对");
        } else {
          for (const m of finalAudit.missing) addWarning(warnings, `小红书${m}`);
          addWarning(warnings, btnReady ? "小红书发布前全项核对未通过，未自动提交" : "小红书「定时发布」按钮未就绪，未自动提交");
        }
      }
    } catch (e) {
      addWarning(warnings, "小红书自动提交定时失败，请手动核对");
    }
  }

  return {
    status: warnings.length ? "warning" : "ok",
    account: initInfo.account,
    video_reused: reusedVideo,
    platform_adjusted_at: xhsPlatformAdjusted ? effectiveXhsSchedFull : "",
    warnings,
    message: warnings.length ? warnings.join("；") : `${reusedFromDraftBox ? "已复用草稿并全项核对通过" : "全项核对通过"}（标题/话题/封面/原创/声明${sched ? `/定时 ${effectiveXhsSchedFull}${xhsPlatformAdjusted ? "·平台顺延" : ""}` : ""}，停在发布前）`,
  };
}

async function dyUploadCoverInDialog(page, filePath) {
  const targetIdx = await page.evaluate(() => {
    const els = [...document.querySelectorAll("input[type=file]")].map((e, i) => ({
      i,
      accept: e.accept || "",
      cls: String(e.className || ""),
      p1: (e.parentElement?.innerText || "").replace(/\s+/g, " ").trim(),
      p2: (e.parentElement?.parentElement?.innerText || "").replace(/\s+/g, " ").trim(),
      p3: (e.parentElement?.parentElement?.parentElement?.innerText || "").replace(/\s+/g, " ").trim(),
    }));
    const hit = els.find(x => (x.p1.includes("上传封面") || x.p2.includes("上传封面")) && !x.p2.includes("生成参考图") && !x.p3.includes("生成参考图") && !x.cls.includes("replace"))
      || els.find(x => (x.p1.includes("上传封面") || x.p2.includes("上传封面") || x.p3.includes("上传封面")) && !x.cls.includes("replace"))
      || els.find(x => x.accept.includes("bmp") && !x.cls.includes("replace"));
    return hit ? hit.i : -1;
  });
  if (targetIdx < 0) return false;
  await page.setInputFiles(`input[type=file] >> nth=${targetIdx}`, [filePath]);
  await page.waitForTimeout(2000);
  assertSafeActionLabel("完成");
  await page.click('loc=role:button[name="完成"]');
  await page.waitForTimeout(1300);
  return true;
}

async function prefillDouyin(page) {
  const warnings = [];
  let reusedVideo = false;
  const curUrl = await page.url();
  if (!PLAT_META.dy.isPublishUrl(curUrl)) {
    await page.goto(PLAT_META.dy.publishUrl, { timeout: 30000, waitUntil: "domcontentloaded" }).catch(() => {});
  }
  const initInfo = await loadPublishReady(page, PLAT_META.dy.publishUrl, async () => {
    const info = await page.evaluate(() => {
      const txt = document.body?.innerText || "";
      const accMatch = txt.match(/@([^\s\n]+)\s+\1创作的原声/) || txt.match(/@([^\s\n]{2,20})/);
      const acc = (accMatch && accMatch[1] !== "好友") ? accMatch[1] : "";
      const descEl = document.querySelector('[contenteditable="true"].editor-kit-container');
      const cleanDesc = (descEl?.innerText || "").replace(/\u200b/g, "").trim();
      return {
        url: location.href,
        txt: txt.slice(0, 1200),
        account: acc,
        titleVal: document.querySelector('input[placeholder="填写作品标题，为作品获得更多流量"]')?.value || "",
        descTxt: cleanDesc,
        vidDur: document.querySelector("video")?.duration || 0,
        hasUploaded: /重新上传/.test(txt),
        hasUploadInput: Boolean(document.querySelector('input[type=file][accept*="video"], input[type=file][accept*="mp4"], input[type=file]')),
      };
    });
    if (isLoginPage(info.url, info.txt) || info.hasUploadInput || info.titleVal.trim() !== "" || info.hasUploaded) return info;
    return null;
  }, "抖音", 2, 10000);
  if (!initInfo) {
    throw new Error("抖音连续刷新 2 次仍未加载出上传入口，已跳过");
  }
  if (isLoginPage(initInfo.url, initInfo.txt)) {
    return { status: "login_required", account: "", warnings, message: "抖音登录已过期，请在 ego lite 重新登录" };
  }
  const hasDraft = initInfo.titleVal.trim() !== "" || initInfo.descTxt !== "";
  if (hasDraft && !FORCE_REPLACE) {
    return { status: "draft_exists", account: initInfo.account, warnings, message: "抖音发布页已有未提交内容，已跳过防覆盖" };
  }
  if (initInfo.hasUploaded && durationsMatch(initInfo.vidDur)) {
    reusedVideo = true;
  } else if (initInfo.hasUploaded && !FORCE_REPLACE) {
    return { status: "draft_exists", account: initInfo.account, warnings, message: "抖音发布页已有其他视频，已跳过防覆盖" };
  } else {
    if (!VIDEO_PATH) throw new Error("缺少成片 MP4 路径");
    const dyUpSel = await page.evaluate(() => {
      if (document.querySelector('input[type=file][accept*="video"]')) return 'input[type=file][accept*="video"] >> nth=0';
      if (document.querySelector('input[type=file][accept*="mp4"]')) return 'input[type=file][accept*="mp4"] >> nth=0';
      return 'input[type=file] >> nth=0';
    });
    await page.setInputFiles(dyUpSel, [VIDEO_PATH]);
    // 不死等进度条走完：标题输入框出现即可先行填表（提单前再确认上传完成）
    const ready = await waitUntil(async () => {
      return await page.evaluate(() => !!document.querySelector('input[placeholder="填写作品标题，为作品获得更多流量"]'));
    }, 60000, 800);
    if (!ready) throw new Error("等待抖音编辑表单出现超时");
    await page.waitForTimeout(800);
  }

  // 1. 标题 + 话题（抖音取前 5 个）
  await page.evaluate(() => {
    const el = document.querySelector('input[placeholder="填写作品标题，为作品获得更多流量"]');
    if (el) el.scrollIntoView({ block: "center" });
  });
  await page.waitForTimeout(250);
  const dyTitleFilled = await setReactControlledInput(page, 'input[placeholder="填写作品标题，为作品获得更多流量"]', TITLE);
  if (dyTitleFilled === false || dyTitleFilled !== TITLE) {
    await page.click('input[placeholder="填写作品标题，为作品获得更多流量"]');
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.type(TITLE);
  }
  if (TITLE.length > 30) warnings.push(`标题 ${TITLE.length} 字超抖音 30 字上限`);
  const dyTags = TAGS.slice(0, 5);
  if (BODY || dyTags.length) {
    await safeSetTextInRichEditor(
      page,
      async () => {
        const pt = await page.evaluate(() => {
          const el = document.querySelector('[contenteditable="true"].editor-kit-container');
          if (!el) return null;
          el.scrollIntoView({ block: "center" });
          const r = el.getBoundingClientRect();
          return { x: Math.round(r.x + Math.min(80, r.width / 2)), y: Math.round(r.y + Math.min(24, r.height / 2)) };
        });
        if (pt) await page.mouse.click(pt.x, pt.y, { label: "focus Douyin rich editor" });
        else await page.click('[contenteditable="true"].editor-kit-container');
      },
      BODY,
      dyTags,
      null,
    );
  }

  // 2. 竖 3:4 + 横 4:3 双封面 — 上传前快照默认图 src，上传后核对发生变化
  const slotPairs = [];
  if (COV_34) slotPairs.push(["竖封面3:4", COV_34]);
  if (COV_43 || COV_169) slotPairs.push(["横封面4:3", COV_43 || COV_169]);
  const dyCovState = { "竖封面3:4": { before: "", uploaded: false }, "横封面4:3": { before: "", uploaded: false } };
  for (const [labelText, filePath] of slotPairs) {
    try {
      dyCovState[labelText].before = await page.evaluate((lbl) => {
        const el = [...document.querySelectorAll("*")].find(e => e.children.length === 0 && (e.innerText || "").trim() === lbl);
        const box = el?.parentElement?.parentElement || el?.parentElement;
        const img = box?.querySelector("img");
        return img && img.src ? img.src : "";
      }, labelText);
      const scrolled = await page.evaluate((lbl) => {
        for (const el of document.querySelectorAll("*")) {
          if (el.children.length === 0 && (el.innerText || "").trim() === lbl) {
            el.scrollIntoView({ block: "center" });
            return true;
          }
        }
        return false;
      }, labelText);
      await page.waitForTimeout(300);
      const slotPos = scrolled ? await page.evaluate((lbl) => {
        for (const el of document.querySelectorAll("*")) {
          if (el.children.length === 0 && (el.innerText || "").trim() === lbl) {
            const r = el.getBoundingClientRect();
            if (r.width > 0 && r.height > 0) {
              return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y - 60) };
            }
          }
        }
        return null;
      }, labelText) : null;
      if (!slotPos) {
        warnings.push(`未找到「${labelText}」槽位`);
        continue;
      }
      await page.mouse.click(slotPos.x, slotPos.y, { label: `open Douyin ${labelText}` });
      await page.waitForTimeout(1400);
      const ok = await dyUploadCoverInDialog(page, filePath);
      if (ok) dyCovState[labelText].uploaded = true;
      else warnings.push(`「${labelText}」未定位到上传框`);
    } catch (e) {
      warnings.push(`「${labelText}」上传未完成，请手动核对`);
    }
  }

  // 3. 自主声明（内容为个人观点或见解 / 内容由AI生成）
  if (DECLARATION === "personal_opinion" || DECLARATION === "ai_generated") {
    const targetLabel = DECLARATION === "ai_generated" ? "内容由AI生成" : "内容为个人观点或见解";
    try {
      const opened = await page.evaluate(() => {
        const lbl = [...document.querySelectorAll("div,span")].find(e => e.children.length === 0 && (e.innerText || "").trim() === "自主声明");
        const box = lbl?.parentElement?.parentElement?.querySelector("[class*=selectBox]");
        if (!box) return false;
        box.scrollIntoView({ block: "center" });
        box.click();
        return true;
      });
      await page.waitForTimeout(900);
      if (opened) {
        const picked = await page.evaluate((optTxt) => {
          const dlg = document.querySelector("[role=dialog], .semi-modal") || document;
          const el = [...dlg.querySelectorAll("label,div,span")].find(e => e.children.length === 0 && (e.innerText || "").trim() === optTxt && e.getBoundingClientRect().width > 0);
          if (el) { el.click(); return true; }
          return false;
        }, targetLabel);
        await page.waitForTimeout(400);
        if (picked) {
          assertSafeActionLabel("确定");
          await page.evaluate(() => {
            const dlg = document.querySelector("[role=dialog], .semi-modal") || document;
            const btn = [...dlg.querySelectorAll("button")].find(b => (b.innerText || "").trim() === "确定");
            if (btn) btn.click();
          });
          await page.waitForTimeout(500);
        } else {
          warnings.push(`未找到自主声明选项「${targetLabel}」`);
        }
      } else {
        warnings.push("未找到抖音自主声明入口");
      }
    } catch (e) {
      warnings.push("抖音自主声明未完成，请手动选择");
    }
  }

  // 4. 定时发布（抖音要求 ≥2 小时，留 5 分钟上传/提单缓冲）
  const sched = computeScheduleForPlatform(SCHEDULE_AT, "dy");
  if (sched) {
    try {
      const minTs = Date.now() + 125 * 60 * 1000;
      const effectiveSched = sched.ts < minTs
        ? (() => { warnings.push(`抖音要求至少 2 小时后定时（含 5 分钟缓冲），原目标 ${sched.time} 过早`); return null; })()
        : sched;
      if (effectiveSched) {
        const dySchedInfo = await page.evaluate(() => {
          const lbl = [...document.querySelectorAll("label")].find(l => (l.innerText || "").trim() === "定时发布");
          if (!lbl) return null;
          lbl.scrollIntoView({ block: "center" });
          return { dataChecked: lbl.getAttribute("data-checked"), r: lbl.getBoundingClientRect().toJSON() };
        });
        if (dySchedInfo) {
          if (dySchedInfo.dataChecked !== "true") {
            await page.mouse.click(Math.round(dySchedInfo.r.x + dySchedInfo.r.width / 2), Math.round(dySchedInfo.r.y + dySchedInfo.r.height / 2), { label: "toggle Douyin scheduled publish" });
            await page.waitForTimeout(800);
          }
          const dtRect = await page.evaluate(() => {
            const el = document.querySelector('input[placeholder="日期和时间"]');
            if (!el) return null;
            el.scrollIntoView({ block: "center" });
            const b = el.getBoundingClientRect();
            return { x: Math.round(b.x + b.width / 2), y: Math.round(b.y + b.height / 2) };
          });
          if (dtRect) {
            await page.mouse.click(dtRect.x, dtRect.y, { label: "focus Douyin schedule input" });
            await page.waitForTimeout(300);
            await page.keyboard.press("ControlOrMeta+a");
            await page.keyboard.type(effectiveSched.full);
            await page.keyboard.press("Enter");
            await page.waitForTimeout(400);
            await page.keyboard.press("Escape").catch(() => {});
            await page.waitForTimeout(300);
          }
          const resVal = await page.evaluate(() => document.querySelector('input[placeholder="日期和时间"]')?.value || "");
          if (!resVal.includes(effectiveSched.time)) {
            warnings.push(`抖音定时时间待核对（当前 ${resVal || "空"}，目标 ${effectiveSched.full}）`);
          }
        } else {
          warnings.push("未找到抖音定时发布选项");
        }
      }
    } catch (e) {
      warnings.push(`抖音定时设置未完成（目标 ${sched.full}）`);
    }
  }

  // 重新提取账号名（防止视频刚传完页面才出现原声标签）
  const finalAcc = await page.evaluate(() => {
    const txt = document.body?.innerText || "";
    const m = txt.match(/@([^\s\n]+)\s+\1创作的原声/) || txt.match(/@([^\s\n]{2,20})/);
    return (m && m[1] !== "好友") ? m[1] : "";
  });

  // 结束前/点击定时发布前：强制全量回读核对整页信息
  const dyAuditOpts = {
    title: TITLE,
    body: BODY,
    tags: dyTags,
    cov34: COV_34,
    cov34Uploaded: dyCovState["竖封面3:4"].uploaded,
    cov34Before: dyCovState["竖封面3:4"].before,
    cov43: COV_43 || COV_169,
    cov43Uploaded: dyCovState["横封面4:3"].uploaded,
    cov43Before: dyCovState["横封面4:3"].before,
    declaration: DECLARATION,
    sched,
  };
  const dyAudit = await verifyDouyinPage(page, dyAuditOpts);
  for (const m of dyAudit.missing) addWarning(warnings, `抖音${m}`);

  if (AUTO_SUBMIT && sched && warnings.length === 0) {
    try {
      const uploadedReady = await waitUntil(async () => await page.evaluate(() => /重新上传/.test(document.body?.innerText || "")), 180000, 1500);
      if (!uploadedReady) {
        addWarning(warnings, "抖音视频仍在上传中，未自动提交");
      } else {
        const finalAudit = await verifyDouyinPage(page, dyAuditOpts);
        const btnReady = await isSubmitBtnReady(page, "发布", false);
        const leadOk = sched.ts >= Date.now() + 125 * 60 * 1000;
        if (finalAudit.ok && btnReady && leadOk) {
          assertSafeActionLabel("发布", true);
          await page.click('loc=role:button[name="发布"]');
          await page.waitForTimeout(4500);
          const pubUrl = await page.url();
          if (/content\/manage/i.test(pubUrl)) {
            return {
              status: "scheduled",
              scheduled_at: sched.full,
              account: finalAcc || initInfo.account,
              video_reused: reusedVideo,
              warnings,
              message: `已通过全项核对并自动提交定时发布（${sched.full}）`,
            };
          }
          addWarning(warnings, "已点击抖音定时发布，但未跳作品管理页，请核对");
        } else {
          for (const m of finalAudit.missing) addWarning(warnings, `抖音${m}`);
          if (!leadOk) addWarning(warnings, `抖音距目标定时不足 2 小时 5 分钟（目标 ${sched.full}），未自动提交`);
          else if (!btnReady) addWarning(warnings, "抖音「发布」按钮未就绪，未自动提交");
          else addWarning(warnings, "抖音发布前全项核对未通过，未自动提交");
        }
      }
    } catch (e) {
      addWarning(warnings, "抖音自动提交定时失败，请手动核对");
    }
  }

  return {
    status: warnings.length ? "warning" : "ok",
    account: finalAcc || initInfo.account,
    video_reused: reusedVideo,
    warnings,
    message: warnings.length ? warnings.join("；") : `全项核对通过（标题/话题/双封/声明${sched ? `/定时 ${sched.full}` : ""}，停在发布前）`,
  };
}

async function wxWalkClick(page, matcherCode, arg) {
  return await page.evaluate(({ code, a }) => {
    const fn = new Function("el", "a", code);
    function walk(root) {
      if (!root) return false;
      for (const el of root.querySelectorAll("*")) {
        if (fn(el, a)) {
          el.scrollIntoView?.({ block: "center" });
          el.click();
          return true;
        }
        if (el.shadowRoot && walk(el.shadowRoot)) return true;
      }
      return false;
    }
    return walk(document);
  }, { code: matcherCode, a: arg });
}

async function prefillWechat(page) {
  const warnings = [];
  let reusedVideo = false;
  const curUrl = await page.url();
  if (!PLAT_META.wx.isPublishUrl(curUrl)) {
    await page.goto(PLAT_META.wx.publishUrl, { timeout: 30000, waitUntil: "domcontentloaded" }).catch(() => {});
  }
  const snap0 = await loadPublishReady(page, PLAT_META.wx.publishUrl, async () => {
    const s = await page.snapshot({ scope: "full_page" });
    if (/填写短标题|支持上传|扫码登录|login\.weixin|微信扫一扫/.test(s)) return s;
    return null;
  }, "视频号", 2, 10000);
  if (!snap0) {
    throw new Error("视频号连续刷新 2 次仍未加载出发布表单，已跳过");
  }
  if (/扫码登录|login\.weixin|微信扫一扫/.test(snap0) && !/填写短标题|支持上传/.test(snap0)) {
    return { status: "login_required", account: "", warnings, message: "微信视频号登录已过期，请在 ego lite 续登" };
  }
  const hasUploaded = /封面预览[\s\S]{0,160}编辑/.test(snap0) && /删除/.test(snap0);
  const mShort0 = snap0.match(/textbox (?:\[ref=|@)(\d+)(?:,\s*loc=css:input\[placeholder="填写短标题有机会获得更多流量"\])?\]?(?:\s+(?:text )?"([^"]*)")?/);
  const curShortVal = (mShort0 && mShort0[2] && mShort0[2] !== "填写短标题有机会获得更多流量") ? mShort0[2] : "";
  const hasFormDescArea = /添加描述/.test(snap0);
  const descHasRealText = Boolean(mShort0) && !hasFormDescArea;
  if ((curShortVal || descHasRealText) && !FORCE_REPLACE) {
    return { status: "draft_exists", account: "", warnings, message: "视频号发布页已有未提交内容，已跳过防覆盖" };
  }
  if (hasUploaded) {
    const vidDur = await page.evaluate(() => {
      let d = 0;
      function walk(root) {
        if (!root || d > 0) return;
        const v = root.querySelector("video");
        if (v && Number.isFinite(v.duration) && v.duration > 0) { d = v.duration; return; }
        for (const el of root.querySelectorAll("*")) {
          if (el.shadowRoot) walk(el.shadowRoot);
        }
      }
      walk(document);
      return d;
    });
    if (durationsMatch(vidDur)) {
      reusedVideo = true;
    } else if (!FORCE_REPLACE) {
      return { status: "draft_exists", account: "", warnings, message: "视频号发布页已有其他视频，已跳过防覆盖" };
    }
  }
  if (!reusedVideo) {
    const mUp = snap0.match(/button (?:\[ref=|@)(\d+)\]?[\s\S]{0,160}支持上传/);
    if (!mUp) throw new Error("未找到视频号上传入口");
    const chooserPromise = page.waitForFileChooser({ timeout: 10000 });
    await page.click("@" + mUp[1]);
    const chooser = await chooserPromise;
    await chooser.setFiles(VIDEO_PATH);
    const ready = await waitUntil(async () => {
      const s = await page.snapshot({ scope: "full_page" });
      return /封面预览[\s\S]{0,160}编辑/.test(s) && /添加描述|视频描述/.test(s);
    }, 240000, 1800);
    if (!ready) throw new Error("等待视频号视频上传解析超时");
    await page.waitForTimeout(1000);
  }

  // 1. 短标题留空，完整标题与前 5 个话题隔一行写入视频介绍
  const snap1 = await page.snapshot({ scope: "full_page" });
  const mAcc = snap1.match(/image\s+(?:text )?"([^"\n]+)"\s+container[\s\S]{0,60}(?:text )?"转发"/);
  const account = mAcc ? mAcc[1] : "";
  const mShort = snap1.match(/textbox (?:\[ref=|@)(\d+)(?:,\s*loc=css:input\[placeholder="填写短标题有机会获得更多流量"\])?\]?/);
  const mDesc = snap1.match(/container (?:\[ref=|@)(\d+)\]?(?:\s*\[editable\])?[^\n]*\n\s*(?:text )?"添加描述"/);
  const wxTagLine = TAGS.slice(0, 5).map(t => "#" + t).join(" ");
  const { wxShortTitle, fullDesc } = resolveWechatTitleAndDesc(TITLE, BODY, wxTagLine);
  // 复用页先核对短标题：与目标不一致时先清空再填（留空规则下也会清掉旧值）
  if (mShort) {
    const curWxShort = await page.evaluate(() => {
      let val = "";
      function walk(r) {
        if (!r || val) return;
        const inp = r.querySelector('input[placeholder="填写短标题有机会获得更多流量"]');
        if (inp) { val = (inp.value || "").trim(); return; }
        for (const el of r.querySelectorAll("*")) if (el.shadowRoot) walk(el.shadowRoot);
      }
      walk(document);
      return val;
    });
    if (curWxShort !== wxShortTitle) {
      await page.fill("@" + mShort[1], wxShortTitle);
    }
  }
  if (fullDesc) {
    const curWxDesc = await page.evaluate(() => {
      let val = "";
      function walk(r) {
        if (!r) return;
        const ed = r.querySelector('.input-editor, [contenteditable="true"]');
        if (ed) {
          const t = (ed.innerText || "").trim();
          if (t.length > val.length) val = t;
        }
        for (const el of r.querySelectorAll("*")) if (el.shadowRoot) walk(el.shadowRoot);
      }
      walk(document);
      return val;
    });
    if (!curWxDesc) {
      if (mDesc) {
        await page.click("@" + mDesc[1]);
        await page.waitForTimeout(200);
        await page.keyboard.insertText(fullDesc);
        await page.waitForTimeout(400);
      } else {
        const focused = await wxWalkClick(page, 'return el.classList?.contains("input-editor") || el.getAttribute?.("contenteditable") === "true";', null);
        if (focused) {
          await page.waitForTimeout(200);
          await page.keyboard.insertText(fullDesc);
          await page.waitForTimeout(400);
        }
      }
    }
  }

  // 2. 封面（3:4）— 上传前快照封面图 src，上传后核对变化
  const cov = COV_34 || COV_169;
  let wxCovBefore = "";
  let wxCovUploaded = false;
  if (cov) {
    try {
      wxCovBefore = await page.evaluate(() => {
        let src = "";
        function walk(r) {
          if (!r || src) return;
          for (const img of r.querySelectorAll("img.cover-img-vertical, img.vertical-img-size")) {
            if (img.src && img.naturalWidth > 0) { src = img.src; return; }
          }
          for (const el of r.querySelectorAll("*")) if (el.shadowRoot) walk(el.shadowRoot);
        }
        walk(document);
        return src;
      });
      const editScrolled = await page.evaluate(() => {
        function walk(root) {
          if (!root) return false;
          for (const el of root.querySelectorAll("*")) {
            if (el.children.length === 0 && (el.textContent || "").trim() === "编辑" && /edit-btn/.test(String(el.className || ""))) {
              el.scrollIntoView({ block: "center" });
              return true;
            }
            if (el.shadowRoot && walk(el.shadowRoot)) return true;
          }
          return false;
        }
        return walk(document);
      });
      await page.waitForTimeout(300);
      const editPos = await page.evaluate(() => {
        function walk(root) {
          if (!root) return null;
          for (const el of root.querySelectorAll("*")) {
            if (el.children.length === 0 && (el.textContent || "").trim() === "编辑" && /edit-btn/.test(String(el.className || ""))) {
              const r = el.getBoundingClientRect();
              if (r.width > 0 && r.height > 0) return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) };
            }
            if (el.shadowRoot) { const hit = walk(el.shadowRoot); if (hit) return hit; }
          }
          return null;
        }
        return walk(document);
      });
      if (editPos) {
        await page.mouse.click(editPos.x, editPos.y, { label: "click WeChat edit cover" });
        await page.waitForTimeout(1200);
        await page.evaluate(() => {
          function walk(root) {
            if (!root) return false;
            for (const el of root.querySelectorAll("*")) {
              if (el.children.length === 0 && (el.textContent || "").trim() === "上传封面") {
                el.scrollIntoView({ block: "center" });
                return true;
              }
              if (el.shadowRoot && walk(el.shadowRoot)) return true;
            }
            return false;
          }
          return walk(document);
        });
        await page.waitForTimeout(250);
        const plusPos = await page.evaluate(() => {
          function walk(root) {
            if (!root) return null;
            for (const el of root.querySelectorAll("*")) {
              if (el.children.length === 0 && (el.textContent || "").trim() === "上传封面") {
                const r = el.getBoundingClientRect();
                if (r.width > 0 && r.height > 0) return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y - 36) };
              }
              if (el.shadowRoot) { const hit = walk(el.shadowRoot); if (hit) return hit; }
            }
            return null;
          }
          return walk(document);
        });
        if (plusPos) {
          const cp = page.waitForFileChooser({ timeout: 8000 });
          await page.mouse.click(plusPos.x, plusPos.y, { label: "click WeChat upload cover tile" });
          const chooser = await cp;
          await chooser.setFiles(cov);
          wxCovUploaded = true;
          await page.waitForTimeout(1800);
          assertSafeActionLabel("确认");
          await page.click('loc=role:button[name="确认"]');
          await page.waitForTimeout(1600);
        } else {
          warnings.push("未定位到视频号封面上传框，请手动上传");
        }
      } else {
        warnings.push("未定位到视频号编辑封面按钮，请手动上传");
      }
    } catch (e) {
      warnings.push("视频号封面自动上传未完成，请手动核对");
    }
  }

  // 3. 位置 → 不显示位置
  if (WX_HIDE_LOCATION) {
    try {
      const openLoc = await wxWalkClick(page, 'return el.classList && el.classList.contains("position-display-wrap");', null);
      await page.waitForTimeout(600);
      if (openLoc) {
        const picked = await wxWalkClick(page, 'return el.classList && el.classList.contains("location-item") && (el.innerText || "").trim() === "不显示位置";', null);
        await page.waitForTimeout(400);
        if (!picked) warnings.push("未选中「不显示位置」，请手动切换");
      } else {
        warnings.push("未找到位置选择框，请手动设为不显示位置");
      }
    } catch (e) {
      warnings.push("位置未自动隐藏，请手动设为不显示位置");
    }
  }

  // 4. 定时发表（打开日历弹窗并改内层 HH:MM 子输入框 + 关闭日历 + 回读核验）
  const sched = computeScheduleForPlatform(SCHEDULE_AT, "wx");
  if (sched) {
    try {
      const radioOk = await wxWalkClick(page, 'return (el.tagName === "LABEL" || el.tagName === "SPAN") && (el.innerText || "").trim() === "定时";', null);
      await page.waitForTimeout(700);
      if (radioOk) {
        const dtRect = await page.evaluate(() => {
          function walk(r) {
            const inp = r.querySelector('input[placeholder="请选择发表时间"]');
            if (inp) {
              inp.scrollIntoView?.({ block: "center" });
              const b = inp.getBoundingClientRect();
              return { x: Math.round(b.x + b.width / 2), y: Math.round(b.y + b.height / 2) };
            }
            for (const el of r.querySelectorAll("*")) if (el.shadowRoot) { const hit = walk(el.shadowRoot); if (hit) return hit; }
            return null;
          }
          return walk(document);
        });
        if (dtRect) {
          await page.mouse.click(dtRect.x, dtRect.y, { label: "open WeChat datetime picker" });
          await page.waitForTimeout(600);
          // 跨月核对（最多翻页 2 次，覆盖当月与下月）
          const targetYM = Number(sched.date.slice(0, 4)) * 12 + Number(sched.date.slice(5, 7));
          for (let step = 0; step < 2; step++) {
            const navInfo = await page.evaluate(() => {
              let ymTxt = "", nextPt = null, prevPt = null;
              function walk(r) {
                for (const el of r.querySelectorAll(".weui-desktop-picker__panel__label, .weui-desktop-picker__header, div, span")) {
                  const t = (el.innerText || "").replace(/\s+/g, " ").trim();
                  if (!ymTxt && /(\d{4})\s*年\s*(\d{1,2})\s*月/.test(t) && el.getBoundingClientRect().width > 0 && t.length <= 24) {
                    ymTxt = t;
                  }
                }
                for (const btn of r.querySelectorAll("a, button")) {
                  const cls = String(btn.className || "");
                  const rect = btn.getBoundingClientRect();
                  if (rect.width <= 0) continue;
                  if (/next/i.test(cls) && !/year/i.test(cls) && !nextPt) nextPt = { x: Math.round(rect.x + rect.width / 2), y: Math.round(rect.y + rect.height / 2) };
                  if (/prev/i.test(cls) && !/year/i.test(cls) && !prevPt) prevPt = { x: Math.round(rect.x + rect.width / 2), y: Math.round(rect.y + rect.height / 2) };
                }
                for (const el of r.querySelectorAll("*")) if (el.shadowRoot) walk(el.shadowRoot);
              }
              walk(document);
              return { ymTxt, nextPt, prevPt };
            });
            const mYM = String(navInfo.ymTxt || "").match(/(\d{4})\s*年\s*(\d{1,2})\s*月/);
            if (!mYM) break;
            const curYM = Number(mYM[1]) * 12 + Number(mYM[2]);
            if (curYM === targetYM) break;
            const pt = targetYM > curYM ? navInfo.nextPt : navInfo.prevPt;
            if (!pt) break;
            await page.mouse.click(pt.x, pt.y, { label: "switch WeChat calendar month" });
            await page.waitForTimeout(300);
          }
          // 先点目标日期（精准避开上个月末尾的重复日期格，如 11 月 30 号）
          const dayNum = String(Number(sched.date.slice(8, 10)));
          const dayPt = await page.evaluate((d) => {
            const hits = [];
            function walk(r) {
              for (const el of r.querySelectorAll("td, .weui-desktop-picker__table td")) {
                if ((el.innerText || "").trim() === d && !/disabled|out/i.test(String(el.className || ""))) {
                  const b = el.getBoundingClientRect();
                  if (b.width > 0 && b.height > 0) hits.push({ x: Math.round(b.x + b.width / 2), y: Math.round(b.y + b.height / 2) });
                }
              }
              for (const el of r.querySelectorAll("*")) if (el.shadowRoot) walk(el.shadowRoot);
            }
            walk(document);
            if (!hits.length) return null;
            // 有多个相同日号时：>=15 选较靠下（当前月而非上月尾），<15 选较靠上（当前月而非下月初）
            hits.sort((a, b) => a.y - b.y);
            return Number(d) >= 15 ? hits[hits.length - 1] : hits[0];
          }, dayNum);
          if (dayPt) {
            await page.mouse.click(dayPt.x, dayPt.y, { label: `pick WeChat date ${sched.date}` });
            await page.waitForTimeout(350);
          }
          const timeSetOk = await page.evaluate((tVal) => {
            function walk(r) {
              for (const inp of r.querySelectorAll('input[placeholder="请选择时间"], input')) {
                if (inp.placeholder === "请选择时间" || /^\d{2}:\d{2}$/.test(inp.value || "")) {
                  const b = inp.getBoundingClientRect();
                  if (b.width > 0) {
                    inp.focus();
                    const proto = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
                    if (proto?.set) proto.set.call(inp, tVal); else inp.value = tVal;
                    inp.dispatchEvent(new Event("input", { bubbles: true }));
                    inp.dispatchEvent(new Event("change", { bubbles: true }));
                    inp.dispatchEvent(new Event("blur", { bubbles: true }));
                    return true;
                  }
                }
              }
              for (const el of r.querySelectorAll("*")) if (el.shadowRoot && walk(el.shadowRoot)) return true;
              return false;
            }
            return walk(document);
          }, sched.time);
          if (!timeSetOk) {
            await page.keyboard.press("Escape").catch(() => {});
          }
          await page.waitForTimeout(300);
          await wxWalkClick(page, 'return (el.children.length === 0) && (el.innerText || "").trim() === "发表时间" && el.getBoundingClientRect().width > 0;', null);
          await page.waitForTimeout(300);
        }
        const dtAfter = await page.evaluate(() => {
          function walk(r) {
            const inp = r.querySelector('input[placeholder="请选择发表时间"]');
            if (inp) return inp.value;
            for (const el of r.querySelectorAll("*")) if (el.shadowRoot) { const hit = walk(el.shadowRoot); if (hit) return hit; }
            return "";
          }
          return walk(document);
        });
        if (!dtAfter.includes(sched.time)) {
          warnings.push(`视频号定时时间待核对（当前 ${dtAfter || "空"}，目标 ${sched.full}）`);
        }
      } else {
        warnings.push("未找到视频号定时发表单选框");
      }
    } catch (e) {
      warnings.push(`视频号定时设置未完成（目标 ${sched.full}）`);
    }
  }

  // 5. 声明原创（精准点击弹窗内 BUTTON「声明原创」，避免误点表单标签 SPAN）
  if (ENABLE_ORIGINAL) {
    try {
      const origRes = await page.evaluate(() => {
        function walk(root) {
          if (!root) return null;
          for (const el of root.querySelectorAll("input[type=checkbox]")) {
            const box = el.closest(".declare-original-checkbox, .common-checkbox, label, .form-item-content") || el.parentElement?.parentElement;
            const txt = (box?.innerText || "").replace(/\s+/g, " ");
            if (txt.includes("声明后") || txt.includes("声明原创") || txt.includes("原创标记")) {
              if (el.checked) return "already";
              el.click();
              return "clicked";
            }
          }
          for (const el of root.querySelectorAll("*")) if (el.shadowRoot) { const r = walk(el.shadowRoot); if (r) return r; }
          return null;
        }
        return walk(document);
      });
      if (origRes === "clicked") {
        // 等视频号原创权益弹窗出现 → 勾选 .original-proto-wrapper 同意框 → 等「声明原创」取消禁用 → 精确点击 → 等弹窗关闭
        await waitUntil(async () => {
          return await page.evaluate(() => {
            function w(r) {
              if (r.querySelector(".original-proto-wrapper")) return true;
              for (const b of r.querySelectorAll("button")) {
                if ((b.innerText || "").trim() === "声明原创") return true;
              }
              for (const el of r.querySelectorAll("*")) if (el.shadowRoot && w(el.shadowRoot)) return true;
              return false;
            }
            return w(document);
          });
        }, 5000, 300);
        // 勾选所有匹配且未选中的「我已阅读并同意」复选框（覆盖 .original-proto-wrapper）
        await page.evaluate(() => {
          function walk(root) {
            if (!root) return false;
            let hit = false;
            for (const wrap of root.querySelectorAll(".original-proto-wrapper")) {
              const cb = wrap.querySelector('input[type="checkbox"]');
              const lbl = wrap.querySelector(".ant-checkbox-wrapper, label, .ant-checkbox-inner");
              if (cb && !cb.checked) {
                if (lbl) lbl.click();
                if (!cb.checked) cb.click();
                hit = true;
              }
            }
            for (const cb of root.querySelectorAll('input[type="checkbox"]')) {
              if (cb.checked) continue;
              const box = cb.closest(".original-proto-wrapper, .protocol-wrap, .agreement");
              if (box && (box.innerText || "").includes("我已阅读并同意")) {
                (cb.closest("label") || cb).click();
                if (!cb.checked) cb.click();
                hit = true;
              }
            }
            for (const el of root.querySelectorAll("*")) if (el.shadowRoot && walk(el.shadowRoot)) hit = true;
            return hit;
          }
          return walk(document);
        });
        await page.waitForTimeout(450);
        // 等「声明原创」按钮去掉 weui-desktop-btn_disabled 后再点（优先点可见的，否则按 snapshot @ref）
        const clickedModalBtn = await page.evaluate(() => {
          function walk(r) {
            const btns = [...r.querySelectorAll("button")].filter(b =>
              (b.innerText || "").trim() === "声明原创" &&
              !b.disabled &&
              !/disabled/i.test(String(b.className || ""))
            );
            const vis = btns.find(b => {
              const rect = b.getBoundingClientRect();
              return rect.width > 20 && rect.height > 10;
            });
            if (vis) { vis.click(); return true; }
            for (const el of r.querySelectorAll("*")) if (el.shadowRoot && walk(el.shadowRoot)) return true;
            return false;
          }
          return walk(document);
        });
        if (!clickedModalBtn) {
          const snapOrig = await page.snapshot();
          const mOrigBtn = snapOrig.match(/button (?:\[ref=|@)(\d+)(?:,\s*loc=role:button\[name="声明原创"\])?\]?[\s\S]{0,30}"声明原创"/);
          assertSafeActionLabel("声明原创");
          if (mOrigBtn) {
            await page.click("@" + mOrigBtn[1]);
          } else {
            await page.evaluate(() => {
              function walk(r) {
                for (const b of r.querySelectorAll("button")) {
                  if ((b.innerText || "").trim() === "声明原创" && !/disabled/i.test(String(b.className || ""))) {
                    b.click();
                    return true;
                  }
                }
                for (const el of r.querySelectorAll("*")) if (el.shadowRoot && walk(el.shadowRoot)) return true;
                return false;
              }
              return walk(document);
            });
          }
        }
        await page.waitForTimeout(600);
      }
      if (!origRes) warnings.push("未找到视频号声明原创复选框，请手动勾选");
    } catch (e) {
      warnings.push("视频号声明原创未能自动勾选，请手动核对");
    }
  }

  // 6. 视频标注（个人观点，仅供参考 / 含AI生成内容）
  if (DECLARATION === "personal_opinion" || DECLARATION === "ai_generated") {
    const targetTxt = DECLARATION === "ai_generated" ? "含AI生成内容" : "个人观点，仅供参考";
    try {
      const opened = await wxWalkClick(page, 'return (el.children.length === 0) && ((el.innerText || "").trim() === "选择视频标注" || (el.innerText || "").trim() === "无需标注");', null);
      await page.waitForTimeout(600);
      if (opened) {
        const picked = await wxWalkClick(page, 'return (el.children.length === 0) && (el.innerText || "").trim() === a;', targetTxt);
        await page.waitForTimeout(400);
        if (!picked) warnings.push(`未找到视频标注选项「${targetTxt}」`);
      } else {
        warnings.push("未找到视频标注下拉框，请手动选择");
      }
    } catch (e) {
      warnings.push("视频标注未能自动选择，请手动核对");
    }
  }

  // 结束前/点击定时发表前：强制全量回读核对整页信息
  const wxTags5 = TAGS.slice(0, 5);
  const wxAuditOpts = {
    fullTitle: TITLE,
    wxShortTitle,
    body: BODY,
    tags: wxTags5,
    cov,
    covUploaded: wxCovUploaded,
    covBefore: wxCovBefore,
    hideLocation: WX_HIDE_LOCATION,
    enableOriginal: ENABLE_ORIGINAL,
    declaration: DECLARATION,
    sched,
  };
  const wxAudit = await verifyWechatPage(page, wxAuditOpts);
  for (const m of wxAudit.missing) addWarning(warnings, `视频号${m}`);

  if (AUTO_SUBMIT && sched && warnings.length === 0) {
    try {
      const btnReady = await waitUntil(async () => await isSubmitBtnReady(page, "发表", true), 180000, 1500);
      const finalAudit = await verifyWechatPage(page, wxAuditOpts);
      if (finalAudit.ok && btnReady) {
        assertSafeActionLabel("发表", true);
        await page.click('loc=role:button[name="发表"]');
        await page.waitForTimeout(4500);
        const pubUrl = await page.url();
        const snapDone = await page.snapshot();
        if (/post\/list/i.test(pubUrl) || /已发表/.test(snapDone)) {
          return {
            status: "scheduled",
            scheduled_at: sched.full,
            account,
            video_reused: reusedVideo,
            warnings,
            message: `已通过全项核对并自动提交定时发表（${sched.full}）`,
          };
        }
        addWarning(warnings, "已点击视频号发表，但未跳列表页，请核对");
      } else {
        for (const m of finalAudit.missing) addWarning(warnings, `视频号${m}`);
        addWarning(warnings, btnReady ? "视频号发布前全项核对未通过，未自动提交" : "视频号「发表」按钮未就绪（可能仍在上传/转码），未自动提交");
      }
    } catch (e) {
      addWarning(warnings, "视频号自动提交定时失败，请手动核对");
    }
  }

  return {
    status: warnings.length ? "warning" : "ok",
    account,
    video_reused: reusedVideo,
    warnings,
    message: warnings.length ? warnings.join("；") : `全项核对通过（短标题/介绍/封面/原创/位置/标注${sched ? `/定时 ${sched.full}` : ""}，停在发表前）`,
  };
}

async function prefillBilibili(page) {
  const warnings = [];
  let reusedVideo = false;
  const curUrl = await page.url();
  if (!PLAT_META.bili.isPublishUrl(curUrl)) {
    await page.goto(PLAT_META.bili.publishUrl, { timeout: 30000, waitUntil: "domcontentloaded" }).catch(() => {});
  }
  const initInfo = await loadPublishReady(page, PLAT_META.bili.publishUrl, async () => {
    const info = await page.evaluate(() => ({
      url: location.href,
      txt: (document.body?.innerText || "").slice(0, 1200),
      titleVal: document.querySelector('input[placeholder="请输入稿件标题"]')?.value || "",
      hasDone: /上传完成/.test(document.body?.innerText || ""),
      hasTitleInput: !!document.querySelector('input[placeholder="请输入稿件标题"]'),
      hasUploadInput: Boolean(document.querySelector('input[type="file"]')),
      tagCount: document.querySelectorAll(".label-item-v2-container").length,
    }));
    if (isLoginPage(info.url, info.txt) || info.hasUploadInput || info.hasTitleInput) return info;
    return null;
  }, "B站", 2, 10000);
  if (!initInfo) {
    throw new Error("B站连续刷新 2 次仍未加载出上传入口，已跳过");
  }
  if (isLoginPage(initInfo.url, initInfo.txt)) {
    return { status: "login_required", account: "", warnings, message: "B站登录已过期，请在 ego lite 重新登录" };
  }
  if (initInfo.hasTitleInput && initInfo.hasDone) {
    if (initInfo.tagCount > 0 && !FORCE_REPLACE) {
      return { status: "draft_exists", account: "", warnings, message: "B站投稿页已有未提交内容，已跳过防覆盖" };
    }
    reusedVideo = true;
  } else {
    if (!VIDEO_PATH) throw new Error("缺少成片 MP4 路径");
    await page.setInputFiles("input[type=file] >> nth=0", [VIDEO_PATH]);
    // 不死等上传完成：标题框出现即可先填标题/标签/简介/封面/声明/分区/定时
    const ready = await waitUntil(async () => {
      return await page.evaluate(() => !!document.querySelector('input[placeholder="请输入稿件标题"]'));
    }, 60000, 800);
    if (!ready) throw new Error("等待 B站编辑表单出现超时");
    await page.waitForTimeout(800);
  }

  // 1. 标题 + 5 个标签
  await page.fill('input[placeholder="请输入稿件标题"]', TITLE);
  if (TITLE.length > 80) warnings.push(`标题 ${TITLE.length} 字超 B站 80 字上限`);

  // 严格遵守 B站 10 个标签硬上限：先读已有标签数并去重，绝不超量继续输入
  const tagSel = 'input[placeholder="按回车键Enter创建标签"] >> nth=0';
  const existingTagInfo = await page.evaluate(() => {
    const names = [...document.querySelectorAll(".label-item-v2-container")]
      .map(el => (el.innerText || "").replace(/[×✕\s]+/g, "").trim())
      .filter(Boolean);
    return { count: names.length, names };
  });
  let curTagCount = existingTagInfo.count;
  const existSet = new Set(existingTagInfo.names.map(s => s.toLowerCase()));
  for (const tag of TAGS.slice(0, 10)) {
    if (curTagCount >= 10) break;
    if (existSet.has(tag.toLowerCase())) continue;
    await page.click(tagSel);
    await page.fill(tagSel, tag);
    await page.keyboard.press("Enter");
    await page.waitForTimeout(260);
    curTagCount = await page.evaluate(() => document.querySelectorAll(".label-item-v2-container").length);
    existSet.add(tag.toLowerCase());
  }
  const biliBio = BILI_DESC || BODY || TITLE;
  if (biliBio) {
    try {
      const curBio = await page.evaluate(() => (document.querySelector(".ql-editor")?.innerText || "").trim());
      if (!curBio || !curBio.includes(biliBio.trim())) {
        await page.click(".ql-editor >> nth=0");
        await page.keyboard.insertText(biliBio);
        await page.waitForTimeout(200);
      }
    } catch (e) {
      warnings.push("B站简介未自动填入，请手动补充");
    }
  }

  // 2. 封面（16:9 + 同步 4:3）— 上传前快照封面图 backgroundImage
  const cov = COV_169 || COV_43 || COV_34;
  let biliCovBefore = "";
  let biliCovUploaded = false;
  if (cov) {
    try {
      biliCovBefore = await page.evaluate(() => {
        const el = [...document.querySelectorAll(".cover-img")].find(x => {
          const bg = getComputedStyle(x).backgroundImage;
          return bg && bg !== "none" && !bg.includes("gradient");
        });
        return el ? getComputedStyle(el).backgroundImage : "";
      });
      await page.evaluate(() => {
        const el = document.querySelector(".cover-empty");
        if (el) el.scrollIntoView({ block: "center" });
      });
      await page.waitForTimeout(300);
      await page.click(".cover-empty >> nth=0");
      await page.waitForTimeout(1100);
      await page.setInputFiles('input[type=file][accept*="image"] >> nth=0', [cov]);
      biliCovUploaded = true;
      await page.waitForTimeout(1800);
      assertSafeActionLabel("完成");
      await page.click(".button.submit >> nth=0");
      await page.waitForTimeout(1000);
      const hasSync = await page.evaluate(() => {
        return !![...document.querySelectorAll("button,span,div")].find(x => x.children.length === 0 && (x.innerText || "").trim() === "确认同步" && x.getBoundingClientRect().width > 0);
      });
      if (hasSync) {
        await page.click('text="确认同步" >> nth=0');
        await page.waitForTimeout(1000);
      }
      const stillDone = await page.evaluate(() => {
        return !![...document.querySelectorAll("div,button,span")].find(x => x.children.length === 0 && (x.innerText || "").trim() === "完成" && x.getBoundingClientRect().width > 0);
      });
      if (stillDone) {
        assertSafeActionLabel("完成");
        await page.click(".button.submit >> nth=-1");
        await page.waitForTimeout(900);
      }
    } catch (e) {
      warnings.push("B站封面自动上传未完成，请手动核对");
    }
  }

  // 3. 创作声明 + 授权声明（自制禁转）
  if (DECLARATION === "personal_opinion" || DECLARATION === "ai_generated" || ENABLE_ORIGINAL) {
    try {
      await page.click('input[placeholder="请选择符合您视频内容的创作声明"]');
      await page.waitForTimeout(600);
      if (DECLARATION === "personal_opinion" || DECLARATION === "ai_generated") {
        const declTxt = DECLARATION === "ai_generated" ? "含AI生成内容" : "个人观点，仅供参考";
        const okDecl = await page.evaluate((txt) => {
          const el = [...document.querySelectorAll("li,div,span,p")].find(e => e.children.length <= 1 && (e.innerText || "").trim() === txt && e.getBoundingClientRect().width > 0 && !e.closest("input"));
          if (el) { el.click(); return true; }
          return false;
        }, declTxt);
        await page.waitForTimeout(350);
        if (!okDecl) warnings.push(`未选中B站创作声明「${declTxt}」`);
      }
      if (ENABLE_ORIGINAL) {
        // 下拉若已收起则重新点开再勾选授权声明
        const authVis = await page.evaluate(() => !![...document.querySelectorAll("li,div,span,p")].find(e => (e.innerText || "").includes("未经作者允许，禁止转载") && e.getBoundingClientRect().width > 0));
        if (!authVis) {
          await page.click('input[placeholder="请选择符合您视频内容的创作声明"]');
          await page.waitForTimeout(500);
        }
        const okAuth = await page.evaluate(() => {
          const el = [...document.querySelectorAll("li,div,span,p")].find(e => e.children.length <= 1 && (e.innerText || "").trim() === "内容为自制：未经作者允许，禁止转载" && e.getBoundingClientRect().width > 0);
          if (el) { el.click(); return true; }
          return false;
        });
        await page.waitForTimeout(350);
        if (!okAuth) warnings.push("未勾选B站「内容为自制：未经作者允许，禁止转载」");
      }
      // 点击「创作声明」标题收起下拉（B站该组件不响应 Escape）
      await page.evaluate(() => {
        const lbl = [...document.querySelectorAll(".creation-statement-container label, .creation-statement-container span, .creation-statement-container p")]
          .find(e => e.children.length === 0 && (e.innerText || "").includes("创作声明"));
        if (lbl) lbl.click();
        else document.querySelector('input[placeholder="请选择符合您视频内容的创作声明"]')?.click();
      });
      await page.keyboard.press("Escape").catch(() => {});
    } catch (e) {
      warnings.push("B站创作声明未自动选完，请手动核对");
    }
  }

  // 4. 分区（默认「人工智能」）
  if (BILI_PARTITION) {
    try {
      const opened = await page.evaluate(() => {
        const box = document.querySelector(".video-human-type .selector-container .select-controller") || document.querySelector(".video-human-type .selector-container");
        if (!box) return false;
        box.scrollIntoView({ block: "center" });
        box.click();
        return true;
      });
      await page.waitForTimeout(600);
      if (opened) {
        const picked = await page.evaluate((partName) => {
          const opts = [...document.querySelectorAll(".drop-list-v2-item, .selector-container li, .bcc-select-list-wrap li, div, p, span")].filter(e =>
            e.children.length === 0 && (e.innerText || "").trim() === partName && e.getBoundingClientRect().width > 0 && !e.closest(".select-controller")
          );
          if (opts.length) { opts[opts.length - 1].click(); return true; }
          return false;
        }, BILI_PARTITION);
        await page.waitForTimeout(400);
        if (!picked) warnings.push(`未找到B站分区「${BILI_PARTITION}」，请手动选择`);
      } else {
        warnings.push("未找到B站分区选择框");
      }
    } catch (e) {
      warnings.push(`B站分区未设为「${BILI_PARTITION}」，请手动核对`);
    }
  }

  // 5. 定时发布（B站按 5 分钟步进，严禁点「立即投稿」）
  const sched = computeScheduleForPlatform(SCHEDULE_AT, "bili");
  if (sched) {
    try {
      const swOk = await page.evaluate(() => {
        const sw = document.querySelector(".time-switch-wrp .switch-container");
        if (!sw) return false;
        sw.scrollIntoView({ block: "center" });
        if (!sw.classList.contains("switch-container-active")) sw.click();
        return true;
      });
      await page.waitForTimeout(700);
      if (swOk) {
        // 选择日期（精确匹配 .date-picker-body-item.date-item 并真实鼠标点击）
        await page.evaluate(() => {
          const el = document.querySelector(".d-time-date-picker-wrp");
          if (el) el.scrollIntoView({ block: "center" });
        });
        await page.waitForTimeout(250);
        const dateBtnPt = await page.evaluate(() => {
          const box = document.querySelector(".time-picker .date-picker-date, .d-time-date-picker-wrp .date-wrp")
            || [...document.querySelectorAll(".time-picker p, .time-picker span")].find(e => /^\d{4}-\d{2}-\d{2}$/.test((e.innerText || "").trim()));
          if (!box) return null;
          const r = box.getBoundingClientRect();
          return r.width > 0 ? { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) } : null;
        });
        if (dateBtnPt) {
          await page.mouse.click(dateBtnPt.x, dateBtnPt.y, { label: "open Bili date picker" });
          await page.waitForTimeout(500);
          // 跨月核对（最多翻页 2 次，覆盖当月与下月）
          const targetYM = Number(sched.date.slice(0, 4)) * 12 + Number(sched.date.slice(5, 7));
          for (let step = 0; step < 2; step++) {
            const navInfo = await page.evaluate(() => {
              const wrp = document.querySelector(".d-time-date-picker-wrp, .date-picker-panel, .date-picker");
              const hdr = wrp ? (wrp.innerText || "").match(/(\d{4})\s*年\s*(\d{1,2})\s*月/) : null;
              const nextBtn = wrp ? [...wrp.querySelectorAll(".date-picker-next-month, [class*=next-month], [class*=arrow-right]")].find(e => e.getBoundingClientRect().width > 0) : null;
              const prevBtn = wrp ? [...wrp.querySelectorAll(".date-picker-prev-month, [class*=prev-month], [class*=arrow-left]")].find(e => e.getBoundingClientRect().width > 0) : null;
              const toPt = el => { if (!el) return null; const r = el.getBoundingClientRect(); return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) }; };
              return { ym: hdr ? [Number(hdr[1]), Number(hdr[2])] : null, nextPt: toPt(nextBtn), prevPt: toPt(prevBtn) };
            });
            if (!navInfo.ym) break;
            const curYM = navInfo.ym[0] * 12 + navInfo.ym[1];
            if (curYM === targetYM) break;
            const pt = targetYM > curYM ? navInfo.nextPt : navInfo.prevPt;
            if (!pt) break;
            await page.mouse.click(pt.x, pt.y, { label: "switch Bili calendar month" });
            await page.waitForTimeout(300);
          }
          const dayNum = String(Number(sched.date.slice(8, 10)));
          const dayPt = await page.evaluate((d) => {
            const cells = [...document.querySelectorAll(".date-picker-body-item.date-item, .date-picker-body-item")]
              .filter(e => (e.innerText || "").trim() === d && !/disable/i.test(String(e.className || "")) && e.getBoundingClientRect().width > 0)
              .map(e => {
                const r = e.getBoundingClientRect();
                return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) };
              });
            if (!cells.length) return null;
            cells.sort((a, b) => a.y - b.y);
            return Number(d) >= 15 ? cells[cells.length - 1] : cells[0];
          }, dayNum);
          if (dayPt) {
            await page.mouse.click(dayPt.x, dayPt.y, { label: `pick Bili date ${sched.date}` });
            await page.waitForTimeout(400);
          }
        }
        // 选择时间（如 18:25）
        const timeOpened = await page.evaluate(() => {
          const ps = [...document.querySelectorAll(".time-picker p, .time-picker span")].filter(e => /^\d{2}:\d{2}$/.test((e.innerText || "").trim()));
          if (ps.length) { ps[0].click(); return true; }
          return false;
        });
        await page.waitForTimeout(500);
        if (timeOpened) {
          const [hhTarget, mmTarget] = sched.time.split(":");
          const clickBiliColVal = async (isHour, val) => {
            const scrolled = await page.evaluate(({ isH, v }) => {
              const cols = [...document.querySelectorAll(".time-picker ul, .time-picker div")].filter(c => {
                const kids = [...c.children].filter(k => /^\d{2}$/.test((k.innerText || "").trim()));
                return kids.length >= (isH ? 20 : 10) && kids.length <= (isH ? 26 : 15);
              });
              const col = isH ? cols[0] : cols[cols.length - 1];
              if (!col) return false;
              const hit = [...col.children].find(k => (k.innerText || "").trim() === v);
              if (!hit) return false;
              hit.scrollIntoView({ block: "center" });
              return true;
            }, { isH: isHour, v: val });
            if (!scrolled) return false;
            await page.waitForTimeout(220);
            const pt = await page.evaluate(({ isH, v }) => {
              const cols = [...document.querySelectorAll(".time-picker ul, .time-picker div")].filter(c => {
                const kids = [...c.children].filter(k => /^\d{2}$/.test((k.innerText || "").trim()));
                return kids.length >= (isH ? 20 : 10) && kids.length <= (isH ? 26 : 15);
              });
              const col = isH ? cols[0] : cols[cols.length - 1];
              const hit = col ? [...col.children].find(k => (k.innerText || "").trim() === v) : null;
              if (!hit) return null;
              const r = hit.getBoundingClientRect();
              return r.width > 0 && r.height > 0 ? { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) } : null;
            }, { isH: isHour, v: val });
            if (pt) {
              await page.mouse.click(pt.x, pt.y, { label: `pick Bili ${isHour ? "hour" : "min"} ${val}` });
              await page.waitForTimeout(220);
              return true;
            }
            return false;
          };
          await clickBiliColVal(true, hhTarget);
          await clickBiliColVal(false, mmTarget);
          // 点 B站「定时发布」文字标题收起时间面板
          await page.evaluate(() => {
            const lbl = [...document.querySelectorAll(".time-switch-wrp *, .time-container *")].find(e => e.children.length === 0 && (e.innerText || "").trim() === "定时发布");
            if (lbl) lbl.click();
          });
          await page.keyboard.press("Escape").catch(() => {});
          await page.waitForTimeout(350);
        }
        const biliSchedNow = await page.evaluate(() => {
          const vals = [...document.querySelectorAll(".time-picker p, .time-picker span, .time-container input")]
            .map(e => ((e.value !== undefined ? e.value : e.innerText) || "").trim())
            .filter(s => /^\d{2}:\d{2}$/.test(s) || /^\d{4}-\d{2}-\d{2}$/.test(s));
          return vals.join(" ");
        });
        if (!biliSchedNow.includes(sched.time)) {
          warnings.push(`B站定时时间待核对（当前 ${biliSchedNow || "空"}，目标 ${sched.full}）`);
        }
      } else {
        warnings.push("未找到B站定时发布开关");
      }
    } catch (e) {
      warnings.push(`B站定时设置未完成（目标 ${sched.full}）`);
    }
  }

  // 结束前/点击立即投稿前：强制全量回读核对整页信息
  const biliTags10 = TAGS.slice(0, 10);
  const biliAuditOpts = {
    title: TITLE,
    bio: biliBio,
    tags: biliTags10,
    cov,
    covUploaded: biliCovUploaded,
    covBefore: biliCovBefore,
    enableOriginal: ENABLE_ORIGINAL,
    declaration: DECLARATION,
    partition: BILI_PARTITION,
    sched,
  };
  const biliAudit = await verifyBilibiliPage(page, biliAuditOpts);
  for (const m of biliAudit.missing) addWarning(warnings, `B站${m}`);

  if (AUTO_SUBMIT && sched && warnings.length === 0) {
    try {
      const uploadedReady = await waitUntil(async () => await page.evaluate(() => /上传完成/.test(document.body?.innerText || "")), 180000, 1500);
      if (!uploadedReady) {
        addWarning(warnings, "B站视频仍在上传中，未自动提交");
      } else {
        const finalAudit = await verifyBilibiliPage(page, biliAuditOpts);
        const btnReady = await page.evaluate(() => {
          const el = [...document.querySelectorAll("button, span, div")].find(x => x.children.length === 0 && (x.innerText || "").trim() === "立即投稿" && x.getBoundingClientRect().width > 10);
          const btn = el ? (el.closest("button, .submit-add") || el) : null;
          return Boolean(btn && !btn.disabled && !/disabled/i.test(String(btn.className || "")));
        });
        if (finalAudit.ok && btnReady) {
          assertSafeActionLabel("立即投稿", true);
          await page.click('text="立即投稿" >> nth=0');
          await page.waitForTimeout(4500);
          const bodyTxt = await page.evaluate(() => (document.body?.innerText || "").slice(0, 600));
          if (/稿件投递成功/.test(bodyTxt)) {
            return {
              status: "scheduled",
              scheduled_at: sched.full,
              account: "",
              video_reused: reusedVideo,
              warnings,
              message: `已通过全项核对并自动提交定时投稿（${sched.full}）`,
            };
          }
          addWarning(warnings, "已点击B站投稿，但未检测到成功提示，请核对");
        } else {
          for (const m of finalAudit.missing) addWarning(warnings, `B站${m}`);
          addWarning(warnings, btnReady ? "B站发布前全项核对未通过，未自动提交" : "B站「立即投稿」按钮未就绪，未自动提交");
        }
      }
    } catch (e) {
      addWarning(warnings, "B站自动提交定时失败，请手动核对");
    }
  }

  return {
    status: warnings.length ? "warning" : "ok",
    account: "",
    video_reused: reusedVideo,
    warnings,
    message: warnings.length ? warnings.join("；") : `全项核对通过（标题/标签/简介/封面/自制禁转/声明/${BILI_PARTITION}${sched ? `/定时 ${sched.full}` : ""}，停在投稿前）`,
  };
}

const HANDLERS = { xhs: prefillXhs, dy: prefillDouyin, wx: prefillWechat, bili: prefillBilibili };

function humanizePublishError(err, label) {
  const s = String(err?.message || err || "").trim();
  if (/^[\u4e00-\u9fa5]/.test(s) && !/page\.(?:click|fill|goto|setInputFiles|waitFor)/.test(s)) {
    return s.slice(0, 120);
  }
  if (/setInputFiles|matched 0 elements/i.test(s) && /upload|file|video/i.test(s)) {
    return `${label}发布页还没加载出视频上传框，请重试`;
  }
  if (/page\.goto.*timed out/i.test(s)) {
    return `${label}发布页打开超时，请检查网络后重试`;
  }
  if (/intercepts pointer events/i.test(s)) {
    return `${label}页面有弹窗或底栏挡住输入框，未能点中`;
  }
  if (/focus or selection is outside/i.test(s)) {
    return `${label}未能点中标题输入框，请重试`;
  }
  if (/waitForFileChooser.*timed out/i.test(s)) {
    return `${label}没能打开文件选择框，请重试`;
  }
  if (/timed out/i.test(s)) {
    return `${label}页面响应超时，请重试`;
  }
  return `${label}未能自动完成，请重试或到发布页核对`;
}

const results = [];
const spaceObjs = [];
let createdSpace = null;
let createdSpaceId = null;
const keptLabelsBySpace = new Map();

function markTabKeep(spaceId, label) {
  if (spaceId == null || !label) return;
  const arr = keptLabelsBySpace.get(spaceId) || [];
  if (!arr.includes(label)) arr.push(label);
  keptLabelsBySpace.set(spaceId, arr);
}

try {
  await emitProgress("正在扫描 ego lite 已打开标签页…", 12);
  const allSpaces = await listTaskSpaces();
  const profileSpaces = allSpaces.filter(s => !s.profileId || s.profileId === PROFILE_ID);
  const foundTabs = {};

  for (const s of profileSpaces) {
    let task;
    try {
      task = s.ownership === "user" ? await claimTaskSpace(s.id) : await useTaskSpace(s.id);
    } catch (e) {
      continue;
    }
    const sid = s.id;
    spaceObjs.push({ id: sid, name: s.name || "", ownership: s.ownership, task, touched: false });
    if (s.name === DEDICATED_SPACE_NAME) {
      createdSpace = task;
      createdSpaceId = sid;
    }
    let tabs = [];
    try { tabs = await task.tabs(); } catch (e) {}
    for (const tb of tabs) {
      const u = String(tb.url || "");
      for (const pk of TARGET_PLATFORMS) {
        const meta = PLAT_META[pk];
        if (!u.includes(meta.host)) continue;
        const isPub = meta.isPublishUrl(u);
        const cur = foundTabs[pk];
        if (!cur || (!cur.isPublish && isPub)) {
          foundTabs[pk] = { spaceId: sid, ownership: s.ownership, label: tb.label, url: u, isPublish: isPub, task };
        }
      }
    }
  }

  const total = TARGET_PLATFORMS.length;
  for (let i = 0; i < total; i++) {
    const pk = TARGET_PLATFORMS[i];
    const meta = PLAT_META[pk];
    if (!meta || !HANDLERS[pk]) continue;
    const basePct = 18 + Math.round((i / total) * 74);
    await emitProgress(`正在预填${meta.label}（${i + 1}/${total}）…`, basePct);

    let reused = false;
    let page = null;
    try {
      const hit = foundTabs[pk];
      if (hit && hit.label) {
        reused = true;
        page = hit.task.page(hit.label);
        markTabKeep(hit.spaceId, hit.label);
        const spRec = spaceObjs.find(x => x.id === hit.spaceId);
        if (spRec) spRec.touched = true;
      } else {
        if (!createdSpace) {
          createdSpace = await createTaskSpace(DEDICATED_SPACE_NAME, { profileId: PROFILE_ID });
          createdSpaceId = createdSpace.spaceId ?? createdSpace.id;
          spaceObjs.push({ id: createdSpaceId, name: DEDICATED_SPACE_NAME, ownership: "agent", task: createdSpace, touched: true });
          page = createdSpace.page("p1");
        } else {
          page = await createdSpace.newPage();
          const spRec = spaceObjs.find(x => x.id === createdSpaceId);
          if (spRec) spRec.touched = true;
        }
        markTabKeep(createdSpaceId, page.label);
      }

      const r = await HANDLERS[pk](page);
      results.push({
        platform: pk,
        label: meta.label,
        reused_tab: reused,
        video_reused: Boolean(r.video_reused),
        account: r.account || "",
        status: r.status || "ok",
        scheduled_at: r.scheduled_at || "",
        platform_adjusted_at: r.platform_adjusted_at || "",
        warnings: r.warnings || [],
        message: r.message || "",
        url: await page.url().catch(() => meta.publishUrl),
      });
    } catch (e) {
      results.push({
        platform: pk,
        label: meta.label,
        reused_tab: reused,
        video_reused: false,
        account: "",
        status: "error",
        warnings: [],
        message: humanizePublishError(e, meta.label),
        url: meta.publishUrl,
      });
    }
  }
} finally {
  for (const sp of spaceObjs) {
    try {
      // 严禁关闭任何发布页：凡是本轮使用过或专用空间里的标签页，无论 ownership 为何一律全部 keep！
      const keepSet = new Set(keptLabelsBySpace.get(sp.id) || []);
      if (sp.touched || sp.name === DEDICATED_SPACE_NAME) {
        const curTabs = await sp.task.tabs().catch(() => []);
        for (const tb of curTabs) {
          if (tb?.label) keepSet.add(tb.label);
        }
      }
      await sp.task.finish({ keep: sp.touched || sp.name === DEDICATED_SPACE_NAME ? [...keepSet] : [] });
    } catch (e) {}
  }
}

console.log("PREFILL_RESULT:" + JSON.stringify({ results }));
