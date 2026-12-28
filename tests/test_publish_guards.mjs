import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.join(__dirname, "..");

function loadPublishAuditors() {
  const src = fs.readFileSync(path.join(rootDir, "app", "publish_prefill.mjs"), "utf8");
  const wStart = src.indexOf("function wechatShortTitleWeight");
  const wEnd = src.indexOf("function computeScheduleForPlatform");
  const aStart = src.indexOf("function evalXhsAudit");
  const aEnd = src.indexOf("async function isSubmitBtnReady");
  assert.ok(wStart >= 0 && wEnd > wStart && aStart >= 0 && aEnd > aStart, "failed to locate pure audit helpers");
  return new Function(
    `${src.slice(wStart, wEnd)}\n${src.slice(aStart, aEnd)}\nreturn { evalXhsAudit, evalDouyinAudit, evalWechatAudit, evalBilibiliAudit };`,
  )();
}

function loadVerifyMatcher(title) {
  const src = fs.readFileSync(path.join(rootDir, "app", "verify_scheduled.mjs"), "utf8");
  const endIdx = src.indexOf("async function readPageCards");
  assert.ok(endIdx > 0, "failed to locate verify matcher helpers");
  return new Function(
    "RUN_CONFIG",
    `${src.slice(0, endIdx)}\nreturn { parseDateTimeNear, matchCardSnippet, matchInCards };`,
  )({ title, platforms: ["xhs"] });
}

test("evalDouyinAudit rejects unchanged cover src after upload", () => {
  const { evalDouyinAudit } = loadPublishAuditors();
  const res = evalDouyinAudit(
    {
      titleVal: "测试标题",
      descTxt: "#AI提示词",
      hasCov34: true,
      cov34Sig: "https://example.com/default-frame.jpg",
      hasCov43: true,
      cov43Sig: "https://example.com/new-43.jpg",
      declTxt: "自主声明 内容为个人观点或见解",
      modalOpen: false,
      schedOn: true,
      dtVal: "2026-12-30 16:08",
    },
    {
      title: "测试标题",
      body: "",
      tags: ["AI提示词"],
      cov34: "c34.png",
      cov34Uploaded: true,
      cov34Before: "https://example.com/default-frame.jpg",
      cov43: "c43.png",
      cov43Uploaded: true,
      cov43Before: "https://example.com/default-frame.jpg",
      declaration: "personal_opinion",
      sched: { date: "2026-12-30", time: "16:08", full: "2026-12-30 16:08" },
    },
  );
  assert.equal(res.ok, false);
  assert.ok(res.missing.some(x => x.includes("竖封面3:4上传后未变化")));
});

test("evalBilibiliAudit blocks null authSelected and missing core tag even at 10 tags", () => {
  const { evalBilibiliAudit } = loadPublishAuditors();
  const res = evalBilibiliAudit(
    {
      titleVal: "测试标题",
      tagsList: ["T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9", "T10"],
      bioTxt: "测试简介",
      hasCover: true,
      coverSig: "url(https://archive.biliimg.com/new.jpg)",
      declVal: "个人观点，仅供参考",
      partTxt: "人工智能",
      modalOpen: false,
      swOn: true,
      schedVals: ["2026-12-30", "16:05"],
    },
    {
      title: "测试标题",
      bio: "测试简介",
      tags: ["AI提示词", "AI思考", "打破认知茧房", "最近发展区", "AI还能这么用"],
      cov: "c169.png",
      covUploaded: true,
      covBefore: "url(https://archive.biliimg.com/old.jpg)",
      enableOriginal: true,
      authSelected: null,
      declaration: "personal_opinion",
      partition: "人工智能",
      sched: { date: "2026-12-30", time: "16:05", full: "2026-12-30 16:05" },
    },
  );
  assert.equal(res.ok, false);
  assert.ok(res.missing.some(x => x.includes("未能确认")));
  assert.ok(res.missing.some(x => x.includes("缺核心标签")));
});

test("evalXhsAudit and evalWechatAudit enforce modal closed, schedule match, and title rules", () => {
  const { evalXhsAudit, evalWechatAudit } = loadPublishAuditors();
  const xhs = evalXhsAudit(
    {
      titleVal: "压根想不到去搜的事，让AI每天主动喂给你",
      descTxt: "#AI提示词",
      hasCover: true,
      coverSig: "https://example.com/cov.png",
      origOn: true,
      declTxt: "笔记含AI合成内容",
      origModalOpen: true,
      schedOn: true,
      dtVal: "2026-12-30 16:03",
    },
    {
      title: "压根想不到去搜的事，让AI每天主动喂给你",
      body: "",
      tags: ["AI提示词"],
      cov: "c34.png",
      covUploaded: false,
      covBefore: "",
      enableOriginal: true,
      needAiDecl: true,
      sched: { date: "2026-12-30", time: "16:03", full: "2026-12-30 16:03" },
      effectiveSchedFull: "2026-12-30 16:03",
    },
  );
  assert.equal(xhs.ok, false);
  assert.ok(xhs.missing.some(x => x.includes("原创弹窗未关闭")));

  const wx = evalWechatAudit(
    {
      shortTitle: "残留旧短标题",
      desc: "压根想不到去搜的事，让AI每天主动喂给你 #AI提示词",
      hasCover: true,
      coverSig: "https://finder.video.qq.com/new.png",
      loc: "不显示位置",
      origOn: true,
      annotation: "个人观点，仅供参考",
      modalOpen: false,
      radioSched: true,
      dtVal: "2026-12-30 16:07",
    },
    {
      fullTitle: "压根想不到去搜的事，让AI每天主动喂给你",
      wxShortTitle: "",
      body: "",
      tags: ["AI提示词"],
      cov: "c34.png",
      covUploaded: false,
      covBefore: "",
      hideLocation: true,
      enableOriginal: true,
      declaration: "personal_opinion",
      sched: { date: "2026-12-30", time: "16:07", full: "2026-12-30 16:07" },
    },
  );
  assert.equal(wx.ok, false);
  assert.ok(wx.missing.some(x => x.includes("短标题应留空")));
});

test("verify_scheduled card matcher prevents cross-row leak and parses yearless dates", () => {
  const { matchInCards, parseDateTimeNear } = loadVerifyMatcher("压根想不到去搜的事，让AI每天主动喂给你");
  const cards = [
    "其他作品 定时发布 2026-12-29 18:00",
    "压根想不到去搜的事，让AI每天主动喂给你 审核中",
  ];
  const m1 = matchInCards(cards, new Date(2026, 11, 28));
  assert.equal(m1.found, true);
  assert.equal(m1.is_scheduled, false);
  assert.equal(m1.scheduled_at, "");

  // Reject short prefix collision when title >= 12 chars
  const m2 = matchInCards(["压根想不到去搜的另一条视频 定时发布 2026-12-30 16:00"], new Date(2026, 11, 28));
  assert.equal(m2.found, false);

  // Parse yearless MM-DD HH:MM across year boundary (Dec 28 -> Jan 02 = next year)
  const dt = parseDateTimeNear("定时发布 01-02 18:30", new Date(2026, 11, 28));
  assert.equal(dt, "2027-01-02 18:30");

  // Prefer timestamp AFTER schedule keyword over earlier submission timestamp
  const biliCard = matchInCards(
    ["压根想不到去搜的事，让AI每天主动喂给你 2026-12-28 17:58:51 定时发布 2026-12-30 16:05"],
    new Date(2026, 11, 28),
  );
  assert.equal(biliCard.found, true);
  assert.equal(biliCard.is_scheduled, true);
  assert.equal(biliCard.scheduled_at, "2026-12-30 16:05");

  const shortKw = parseDateTimeNear("提交于 2026-12-28 17:58:51 将于 12-30 16:05 发布", new Date(2026, 11, 28));
  assert.equal(shortKw, "2026-12-30 16:05");
});
