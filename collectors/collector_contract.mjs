// Shared pure contract layer for multi-platform collectors (zero browser/IO side effects).
// Used by collectors/collect_metrics.mjs and verified directly by tests/test_collector_contract.mjs.

export function normalizeAuthOrRiskStatus(pv) {
  if (!pv || typeof pv !== "object") {
    return { status: "error", auth_expired: false, error: "empty platform payload" };
  }
  const errTxt = String(pv.error || "");
  if (pv.status === "risk_blocked") return pv;
  if (pv.auth_expired || pv.status === "auth_expired" || /登录已过期|请重新登录|auth_expired|need_login/i.test(errTxt)) {
    return { ...pv, status: "auth_expired", auth_expired: true };
  }
  return pv;
}

export function validatePlatformContract(pk, pdata, mode = "full", nowSecOverride = null) {
  const miss = [];
  if (!pdata || typeof pdata !== "object") {
    return { ok: false, missing: ["platform_payload"] };
  }
  const acc = pdata.account || {};
  const okFlags = pdata.api_ok || {};
  const exp = Array.isArray(pdata.expected_details)
    ? pdata.expected_details
    : (Array.isArray(pdata.expected_detail_ids) ? pdata.expected_detail_ids : []);
  const isFull = mode === "full";

  if (pk === "xiaohongshu") {
    if (!acc.personal_info || acc.personal_info.fans_count == null) miss.push("personal_info.fans_count");
    if (!okFlags.posted) miss.push("posted_status");
    if (!okFlags.notes_list) miss.push("notes_list");
    if (isFull) {
      for (const k of ["account_base", "audience_source", "view_periods", "fans_overall", "active_fans"]) {
        if (acc[k] == null) miss.push(`account.${k}`);
      }
      const dets = pdata.note_details || {};
      for (const id of exp) {
        const d = dets[id];
        if (!d) { miss.push(`detail:${id}`); continue; }
        for (const f of ["base", "trend", "source", "portrait"]) {
          if (d[f] == null) miss.push(`detail:${id}.${f}`);
        }
      }
    }
  } else if (pk === "wechat_channels") {
    if (acc.fans_count == null) miss.push("auth.fans_count");
    if (acc.fans_trend == null) miss.push("account.fans_trend");
    if (!okFlags.post_list_manage) miss.push("post_list_manage");
    if (isFull) {
      if (acc.fans_num_exact == null) miss.push("account.fans_num_exact");
      if (acc.all_post_total_7d == null) miss.push("account.all_post_total_7d");
      if (!okFlags.stat_post_list) miss.push("stat_post_list");
      const rows = Array.isArray(pdata.stat_post_list) ? pdata.stat_post_list : [];
      if (rows.some(r => !r || !String(r.dom_play || "").trim())) miss.push("stat_post_list.dom_play");
      const dets = pdata.post_details || {};
      for (const id of exp) {
        const d = dets[id];
        if (!d) { miss.push(`detail:${id}`); continue; }
        if (d.lost_rate == null) miss.push(`detail:${id}.lost_rate`);
        if (d.source_aggregate == null) miss.push(`detail:${id}.source_aggregate`);
      }
    }
  } else if (pk === "douyin") {
    if (acc.follower_count == null) miss.push("account.follower_count");
    if (!okFlags.work_list) miss.push("works_manage");
    if (isFull) {
      for (const k of ["author_diagnosis", "dashboard_7d", "dashboard_fans_7d", "top3"]) {
        if (acc[k] == null) miss.push(`account.${k}`);
      }
      if (!okFlags.works_data_list) miss.push("works_data_list");
      const wmIds = new Set((Array.isArray(pdata.works_manage) ? pdata.works_manage : []).map(w => String(w?.item_id || "")).filter(Boolean));
      const wdList = Array.isArray(pdata.works_data_list) ? pdata.works_data_list : [];
      if (wdList.length > 0 && wmIds.size < wdList.length) {
        miss.push(`works_manage.count(${wmIds.size}<${wdList.length})`);
      }
      const dets = pdata.work_details || {};
      for (const id of exp) {
        const d = dets[id];
        if (!d) { miss.push(`detail:${id}`); continue; }
        for (const f of ["mget", "metrics_trend", "play_source", "search_keyword", "portrait", "audience_others", "item_compare"]) {
          if (d[f] == null) miss.push(`detail:${id}.${f}`);
        }
      }
    }
  } else if (pk === "bilibili") {
    if (!acc.nav || (!acc.nav.mid && !acc.nav.uname)) miss.push("account.nav");
    if (acc.home == null) miss.push("account.home");
    if (acc.up_status == null) miss.push("account.up_status");
    if (!okFlags.archives_list) miss.push("archives_list");
    if (isFull) {
      for (const k of ["fans_stat_num", "fans_portrayal", "recent_compare"]) {
        if (acc[k] == null) miss.push(`account.${k}`);
      }
      const dets = pdata.work_details || {};
      const arcByBvid = new Map((Array.isArray(pdata.archives_list) ? pdata.archives_list : []).map(it => [String(it?.Archive?.bvid || ""), Number(it?.Archive?.ptime || 0)]));
      const nowSec = nowSecOverride != null ? nowSecOverride : Math.floor(Date.now() / 1000);
      for (const id of exp) {
        const d = dets[id];
        if (!d) { miss.push(`detail:${id}`); continue; }
        const ptime = arcByBvid.get(String(id)) || 0;
        const ageHours = ptime > 0 ? (nowSec - ptime) / 3600 : 999;
        for (const f of ["compare", "play_analyze", "limit", "graph"]) {
          if (f === "graph" && ageHours < 24) continue;
          if (d[f] == null) miss.push(`detail:${id}.${f}`);
        }
        if (d.overview == null && d.trans_fans == null) {
          miss.push(`detail:${id}.overview_or_trans_fans`);
        }
      }
    }
  }
  return { ok: miss.length === 0, missing: miss };
}

export function applyPlatformContract(pk, rawPv, prevOkPv, mode = "full", prevCollectedAt = "") {
  let pv = normalizeAuthOrRiskStatus(rawPv);
  if (pv.status === "ok") {
    const check = validatePlatformContract(pk, pv, mode);
    pv = { ...pv, completeness_check: check };
    if (!check.ok) {
      pv = {
        ...pv,
        status: "incomplete",
        incomplete_fields: check.missing,
        error: `数据不完整（缺 ${check.missing.length} 项）：${check.missing.slice(0, 8).join(", ")}`,
      };
    }
  }
  // Never overwrite a valid same-day snapshot with an incomplete/errored/auth_expired payload
  if (pv.status !== "ok" && prevOkPv && prevOkPv.status === "ok") {
    return {
      ...prevOkPv,
      status: pv.status,
      stale_preserved: true,
      stale_from: prevCollectedAt || "",
      auth_expired: Boolean(pv.auth_expired),
      error: pv.error || "",
      incomplete_fields: Array.isArray(pv.incomplete_fields) ? pv.incomplete_fields : [],
      missing_apis: Array.isArray(pv.missing_apis) ? pv.missing_apis : [],
      relogin_diag: Array.isArray(pv.relogin_diag) ? pv.relogin_diag : [],
    };
  }
  return pv;
}

export function buildFailureLogRows(snapshot, { trigger = "manual", shouldRun = () => true, ts = "" } = {}) {
  const rows = [];
  for (const [pk, pv] of Object.entries((snapshot && snapshot.platforms) || {})) {
    if (!shouldRun(pk)) continue;
    if (!pv || pv.status !== "ok") {
      rows.push({
        ts,
        date: snapshot?.date || "",
        trigger,
        mode: snapshot?.mode || "full",
        platform: pk,
        status: pv?.status || "error",
        error: String(pv?.error || "").slice(0, 300),
        stale_preserved: Boolean(pv?.stale_preserved),
        missing_fields: Array.isArray(pv?.incomplete_fields) ? pv.incomplete_fields.slice(0, 30) : [],
        missing_apis: Array.isArray(pv?.missing_apis) ? pv.missing_apis.slice(0, 30) : [],
        relogin_diag: Array.isArray(pv?.relogin_diag) ? pv.relogin_diag.slice(-6) : [],
      });
    }
  }
  return rows;
}
