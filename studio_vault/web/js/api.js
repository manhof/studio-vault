/**
 * Loopback JSON-RPC client, media URL builders, and DOM helpers for Studio Vault.
 */

let cachedToken = null;
const cssTokenCache = new Map();

export function getAuthToken() {
  if (cachedToken) return cachedToken;
  const meta = document.querySelector('meta[name="vault-token"]');
  if (meta && meta.content) {
    cachedToken = meta.content.trim();
    return cachedToken;
  }
  const params = new URLSearchParams(window.location.search);
  const fromQuery = params.get("t");
  if (fromQuery) {
    cachedToken = fromQuery.trim();
  }
  return cachedToken || "";
}

export async function api(method, params = {}) {
  const token = getAuthToken();
  const response = await fetch(`/api/${encodeURIComponent(method)}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Vault-Token": token,
    },
    body: JSON.stringify(params || {}),
  });
  let payload = null;
  try {
    payload = await response.json();
  } catch (_err) {
    throw new Error(`RPC ${method} failed with HTTP ${response.status}`);
  }
  if (!response.ok || !payload || payload.ok === false) {
    throw new Error(payload?.error || `RPC ${method} failed (${response.status})`);
  }
  return payload.result;
}

export function audioUrl(bounceId) {
  if (!bounceId) return "";
  return `/audio/${encodeURIComponent(bounceId)}?t=${encodeURIComponent(getAuthToken())}`;
}

export function coverUrl(projectId, cacheBust = "") {
  if (!projectId) return "";
  const suffix = cacheBust ? `&v=${encodeURIComponent(cacheBust)}` : "";
  return `/cover/${encodeURIComponent(projectId)}?t=${encodeURIComponent(getAuthToken())}${suffix}`;
}

export function fmtTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "00:00";
  const total = Math.floor(seconds);
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hrs > 0) {
    return `${String(hrs).padStart(2, "0")}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function fmtBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

export function cssToken(varName, fallback = "") {
  if (cssTokenCache.has(varName)) return cssTokenCache.get(varName);
  const val = getComputedStyle(document.documentElement).getPropertyValue(varName).trim();
  if (val) cssTokenCache.set(varName, val);
  return val || fallback;
}

export function clearCssTokenCache() {
  cssTokenCache.clear();
}

export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, val] of Object.entries(attrs || {})) {
    if (val === null || val === undefined || val === false) continue;
    if (key === "className") {
      node.className = val;
    } else if (key === "dataset" && typeof val === "object") {
      Object.assign(node.dataset, val);
    } else if (key === "style" && typeof val === "object") {
      for (const [sk, sv] of Object.entries(val)) {
        if (sk.startsWith("--")) node.style.setProperty?.(sk, sv);
        else node.style[sk] = sv;
      }
    } else if (key.startsWith("on") && typeof val === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), val);
    } else if (val === true) {
      node.setAttribute(key, "");
    } else {
      node.setAttribute(key, String(val));
    }
  }
  const list = Array.isArray(children) ? children : [children];
  for (const child of list) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
  }
  return node;
}
