({
  request: {
    url: "{{baseUrl}}".replace(/\/+$/, "").replace(/\/v1$/, "") + "/v1/usage",
    method: "GET",
    headers: { Authorization: "Bearer {{apiKey}}" },
  },
  extractor: function (response) {
    if (!response || !response.oktt) throw new Error("额度暂不可用");
    var quota = response.oktt;
    if (quota.status === "unauthorized") {
      return [{ planName: "凭据已失效", isValid: false, invalidMessage: "凭据已失效" }];
    }
    if (quota.status !== "ready") {
      return [{ planName: quota.status === "scheduled" ? "随会话调度" : quota.status === "unlimited" ? "不限额" : "暂无快照", isValid: true, unit: "%" }];
    }
    if (quota.kind === "balance") {
      if (quota.source !== "ok" || quota.unit !== "USD" || typeof quota.remaining_usd !== "number" || !Number.isFinite(quota.remaining_usd)) {
        throw new Error("余额数据无效");
      }
      return [{ planName: "账户余额", isValid: true, remaining: quota.remaining_usd, unit: "USD" }];
    }
    var rows = [];
    function append(windows, name) {
      (windows || []).forEach(function (window) {
        var pct = window.used_percent;
        if (typeof pct !== "number" || !Number.isFinite(pct) || pct < 0) return;
        var minutes = window.minutes;
        if (typeof minutes !== "number" || !Number.isFinite(minutes) || minutes <= 0) return;
        var reset = typeof window.resets_at === "number" ? window.resets_at * 1000 : Date.parse(window.resets_at);
        if (Number.isFinite(reset) && reset <= Date.now()) return;
        var period = minutes >= 1440 ? (minutes / 1440) + "d" : (minutes / 60) + "h";
        var eta = "";
        if (Number.isFinite(reset)) {
          var seconds = Math.floor((reset - Date.now()) / 1000);
          var hours = Math.floor(seconds / 3600);
          var pad = function (n) { return String(n).padStart(2, "0"); };
          eta = seconds >= 86400 ? Math.floor(seconds / 86400) + "d" + pad(hours % 24) + "h" : hours + "h" + pad(Math.floor(seconds % 3600 / 60)) + "m";
          eta = " (" + eta + ")";
        }
        rows.push({planName: (name ? name + " " : "") + period + " " + pct.toFixed(1) + "%" + eta, isValid: true, used: pct, total: 100, remaining: Math.max(0, 100 - pct), unit: "%"});
      });
    }
    if (quota.pools) {
      append(quota.pools.Gemini, "Gemini");
      append(quota.pools.Claude, "Claude");
    } else append(quota.windows, "");
    return rows;
  },
})
