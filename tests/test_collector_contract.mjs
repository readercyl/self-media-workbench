import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  applyPlatformContract,
  buildFailureLogRows,
  validatePlatformContract,
} from "../collectors/collector_contract.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

test("collect_metrics.mjs does not reference undefined existingSnap", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "collectors", "collect_metrics.mjs"), "utf8");
  assert.equal(/\bexistingSnap\b/.test(src), false, "existingSnap must be existingToday");
  assert.equal(/\bexistingToday\b/.test(src), true);
});

test("douyin completeness catches works_manage count race", () => {
  const pv = {
    status: "ok",
    account: { follower_count: 10, author_diagnosis: {}, dashboard_7d: {}, dashboard_fans_7d: {}, top3: [] },
    api_ok: { work_list: true, works_data_list: true },
    works_manage: [{ item_id: "1" }],
    works_data_list: [{ item_id: "1" }, { item_id: "2" }],
    expected_detail_ids: [],
    work_details: {},
  };
  const chk = validatePlatformContract("douyin", pv, "full");
  assert.equal(chk.ok, false);
  assert.ok(chk.missing.some(x => x.includes("works_manage.count(1<2)")));
});

test("applyPlatformContract preserves previous good payload when fresh run is incomplete", () => {
  const prevOk = {
    status: "ok",
    account: { follower_count: 20, author_diagnosis: { a: 1 }, dashboard_7d: {}, dashboard_fans_7d: {}, top3: [] },
    api_ok: { work_list: true, works_data_list: true },
    works_manage: [{ item_id: "1" }, { item_id: "2" }],
    works_data_list: [{ item_id: "1" }, { item_id: "2" }],
    expected_detail_ids: [],
    work_details: {},
  };
  const badFresh = {
    status: "ok",
    account: { follower_count: 20, author_diagnosis: { a: 1 }, dashboard_7d: {}, dashboard_fans_7d: {}, top3: [] },
    api_ok: { work_list: true, works_data_list: true },
    works_manage: [{ item_id: "1" }],
    works_data_list: [{ item_id: "1" }, { item_id: "2" }],
    expected_detail_ids: [],
    work_details: {},
  };
  const out = applyPlatformContract("douyin", badFresh, prevOk, "full", "2026-12-26 10:15:00");
  assert.equal(out.status, "incomplete"); // retry still triggers!
  assert.equal(out.stale_preserved, true);
  assert.equal(out.works_manage.length, 2); // good data preserved!
  assert.equal(out.stale_from, "2026-12-26 10:15:00");
});

test("applyPlatformContract normalizes auth_expired from error text", () => {
  const out = applyPlatformContract("wechat_channels", { status: "error", error: "登录已过期，请扫码" }, null, "full");
  assert.equal(out.status, "auth_expired");
  assert.equal(out.auth_expired, true);
});

test("buildFailureLogRows emits uniform diagnostics only for non-ok platforms", () => {
  const snap = {
    date: "2026-12-26",
    mode: "full",
    platforms: {
      xiaohongshu: { status: "ok" },
      douyin: { status: "incomplete", error: "missing", stale_preserved: true, incomplete_fields: ["works_manage.count(1<2)"] },
    },
  };
  const rows = buildFailureLogRows(snap, { trigger: "schedule", ts: "2026-12-26 22:15:00" });
  assert.equal(rows.length, 1);
  assert.equal(rows[0].platform, "douyin");
  assert.equal(rows[0].stale_preserved, true);
  assert.deepEqual(rows[0].missing_fields, ["works_manage.count(1<2)"]);
});
