(() => {
  "use strict";

  const isEn = (document.documentElement.lang || "en").toLowerCase().startsWith("en");
  const lang = isEn ? "en" : "ru";
  const T = isEn
    ? {
        resend: "Resend code",
        resendWait: (s) => `Resend in ${s}s`,
        badEmail: "Enter a valid email address.",
        sending: "Sending a 6-digit code to your email…",
        sendFail: (st) => `Could not send code (HTTP ${st})`,
        sentTo: (m) => `We sent a 6-digit code to ${m}.`,
        sendErr: "Could not send verification code.",
        badOtp: "Enter the 6-digit code from your email.",
        verifying: "Verifying code…",
        verifyFail: (st) => `Verification failed (HTTP ${st})`,
        entering: "Signing in to Umivo Workspace…",
        wrongOtp: "Invalid verification code.",
      }
    : {
        resend: "Отправить ещё раз",
        resendWait: (s) => `Повторить через ${s} с`,
        badEmail: "Введите корректный email-адрес.",
        sending: "Отправляем 6-значный код на почту…",
        sendFail: (st) => `Ошибка отправки (HTTP ${st})`,
        sentTo: (m) => `Мы отправили 6 цифр на ${m}.`,
        sendErr: "Не удалось отправить код.",
        badOtp: "Введите 6 цифр из письма.",
        verifying: "Проверяем код…",
        verifyFail: (st) => `Ошибка проверки (HTTP ${st})`,
        entering: "Входим в рабочее пространство Umivo…",
        wrongOtp: "Неверный код.",
      };

  const emailForm = document.getElementById("email-form");
  const emailInput = document.getElementById("email-input");
  const emailBtn = document.getElementById("email-btn");
  const codeForm = document.getElementById("email-code-form");
  const codeInput = document.getElementById("email-code-input");
  const verifyBtn = document.getElementById("email-verify-btn");
  const resendBtn = document.getElementById("email-resend-btn");
  const resetBtn = document.getElementById("email-reset-btn");
  const googleBtn = document.getElementById("google-btn");
  const tgBtn = document.getElementById("telegram-btn");
  const statusBox = document.getElementById("auth-status");

  let challengeId = null;
  let resendTimer = null;

  const setStatus = (text, kind = "") => {
    if (!statusBox) return;
    if (!text) { statusBox.hidden = true; statusBox.textContent = ""; return; }
    statusBox.hidden = false;
    statusBox.className = kind ? `status ${kind}` : "status";
    statusBox.textContent = text;
  };

  const clearTimer = () => {
    if (resendTimer) { window.clearInterval(resendTimer); resendTimer = null; }
  };

  const setBusy = (busy) => {
    if (emailBtn) emailBtn.disabled = busy;
    if (verifyBtn) verifyBtn.disabled = busy;
    if (googleBtn) googleBtn.style.pointerEvents = busy ? "none" : "";
    if (tgBtn) tgBtn.style.pointerEvents = busy ? "none" : "";
  };

  const startCountdown = (seconds = 60) => {
    clearTimer();
    if (!resendBtn) return;
    let left = Math.max(1, Math.round(Number(seconds || 60)));
    const tick = () => {
      if (left <= 0) {
        clearTimer();
        resendBtn.disabled = false;
        resendBtn.textContent = T.resend;
        return;
      }
      resendBtn.disabled = true;
      resendBtn.textContent = T.resendWait(left);
      left -= 1;
    };
    tick();
    resendTimer = window.setInterval(tick, 1000);
  };

  const resetFlow = () => {
    clearTimer();
    challengeId = null;
    if (codeInput) codeInput.value = "";
    if (codeForm) codeForm.hidden = true;
    if (emailForm) emailForm.hidden = false;
    if (resendBtn) { resendBtn.disabled = false; resendBtn.textContent = T.resend; }
    setStatus("");
    emailInput?.focus();
  };

  const sendCode = async (rawEmail) => {
    const email = String(rawEmail || "").trim().toLowerCase();
    if (!email || !email.includes("@")) {
      emailInput?.focus();
      setStatus(T.badEmail, "err");
      return;
    }
    setBusy(true);
    setStatus(T.sending);
    try {
      const res = await fetch("/api/v1/auth/email/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ email, lang }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.challenge_id) {
        throw new Error(data.error?.message || data.error || T.sendFail(res.status));
      }
      challengeId = data.challenge_id;
      if (emailForm) emailForm.hidden = true;
      if (codeForm) codeForm.hidden = false;
      if (codeInput) { codeInput.value = ""; codeInput.focus(); }
      startCountdown(data.resend_after || 60);
      setStatus(T.sentTo(data.email_masked || email), "ok");
    } catch (err) {
      setStatus(err?.message || T.sendErr, "err");
    } finally {
      setBusy(false);
    }
  };

  codeInput?.addEventListener("input", () => {
    const clean = String(codeInput.value || "").replace(/\D/g, "").slice(0, 6);
    if (codeInput.value !== clean) codeInput.value = clean;
  });

  emailForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    void sendCode(emailInput?.value || "");
  });

  resendBtn?.addEventListener("click", () => {
    if (resendBtn.disabled) return;
    void sendCode(emailInput?.value || "");
  });

  resetBtn?.addEventListener("click", resetFlow);

  codeForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!challengeId || !codeInput) return;
    const code = String(codeInput.value || "").replace(/\D/g, "").slice(0, 6);
    if (code.length !== 6) {
      codeInput.focus();
      setStatus(T.badOtp, "err");
      return;
    }
    setBusy(true);
    setStatus(T.verifying);
    try {
      const res = await fetch("/api/v1/auth/email/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ challenge_id: challengeId, code }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.error?.message || data.error || T.verifyFail(res.status));
      }
      clearTimer();
      setStatus(T.entering, "ok");
      window.location.replace("/");
    } catch (err) {
      setStatus(err?.message || T.wrongOtp, "err");
      codeInput.select?.();
      setBusy(false);
    }
  });

  window.addEventListener("beforeunload", clearTimer);
})();
