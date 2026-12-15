({
  request: {
    url: "{{baseUrl}}".replace(/\/+$/, "").replace(/\/v1$/, "") + "/v1/kiro/usage",
    method: "GET",
    headers: {
      "Authorization": "Bearer {{apiKey}}",
      "User-Agent": "cc-switch/1.0"
    }
  },
  extractor: function(response) {
    const p = response && response.primary;
    if (!p || !p.plan) {
      return {
        isValid: false,
        invalidMessage: (response && response.detail) ? String(response.detail) : "Failed to fetch Kiro quota"
      };
    }
    const bonusRem = (p.bonus_total && p.bonus_total.remaining) || 0;
    const resetText = p.next_reset_date ? `${p.days_until_reset}d reset (${p.next_reset_date})` : "";
    const extraParts = [];
    if (bonusRem > 0) extraParts.push(`Bonus ${bonusRem}`);
    if (resetText) extraParts.push(resetText);
    return {
      isValid: true,
      planName: p.subscription_title || "Kiro Pro",
      used: p.plan.used,
      total: p.plan.limit,
      remaining: p.plan.remaining,
      unit: "credits",
      extra: extraParts.join(" · ")
    };
  }
})
