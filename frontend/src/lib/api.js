const API_URL = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(/\/$/, "");

export class ApiError extends Error {
  constructor(message, status = 0, payload = null, code = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
    this.code = code;
  }
}

function buildApiError(status, data) {
  let detail = data?.detail ?? data;
  if (Array.isArray(detail)) {
    detail = detail
      .map((item) => `${(item.loc || []).filter((part) => part !== "body").join(".")}: ${item.msg}`)
      .join("; ");
  }
  let code = null;
  if (detail && typeof detail === "object") {
    code = detail.code || null;
    detail = detail.message || "Something went wrong. Please try again.";
  }
  if (typeof detail !== "string" || !detail) detail = "Something went wrong. Please try again.";
  return new ApiError(detail, status, data, code);
}

async function request(path, { method = "GET", body, isForm = false } = {}) {
  const headers = {};
  const token = localStorage.getItem("tm_token");
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined && !isForm) headers["Content-Type"] = "application/json";

  let response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("Cannot reach the TalentMatch server. Is the API running?", 0);
  }

  if (response.status === 204) return null;

  const contentType = response.headers.get("content-type") || "";
  const data = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) throw buildApiError(response.status, data);

  return data;
}

export async function streamChat(payload, { onToken, onDone, signal } = {}) {
  const headers = { "Content-Type": "application/json" };
  const token = localStorage.getItem("tm_token");
  if (token) headers.Authorization = `Bearer ${token}`;

  let response;
  try {
    response = await fetch(`${API_URL}/api/chat`, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      signal,
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError("Cannot reach the TalentMatch server. Is the API running?", 0);
  }

  if (!response.ok) {
    const contentType = response.headers.get("content-type") || "";
    const data = contentType.includes("application/json")
      ? await response.json()
      : await response.text();
    throw buildApiError(response.status, data);
  }

  if (!response.body) {
    throw new ApiError("This browser does not support chat streaming.", 0);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let eventName = "message";
  let dataLines = [];

  function dispatch() {
    if (!dataLines.length) {
      eventName = "message";
      return;
    }
    const raw = dataLines.join("\n");
    const current = eventName;
    dataLines = [];
    eventName = "message";
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch {
      return;
    }
    if (current === "token") {
      onToken?.(parsed.text || "");
    } else if (current === "done") {
      onDone?.(parsed);
    } else if (current === "error") {
      throw new ApiError(parsed.message || "The assistant stopped early.", 0);
    }
  }

  function handleLine(line) {
    if (!line) {
      dispatch();
      return;
    }
    if (line.startsWith("event:")) eventName = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
  }

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, "\n");
      let index;
      while ((index = buffer.indexOf("\n")) !== -1) {
        handleLine(buffer.slice(0, index));
        buffer = buffer.slice(index + 1);
      }
    }
    if (buffer) handleLine(buffer);
    dispatch();
  } finally {
    reader.releaseLock();
  }
}

export const api = {
  get: (path) => request(path),
  post: (path, body) => request(path, { method: "POST", body }),
  put: (path, body) => request(path, { method: "PUT", body }),
  patch: (path, body) => request(path, { method: "PATCH", body }),
  delete: (path) => request(path, { method: "DELETE" }),
  upload: (path, file) => {
    const form = new FormData();
    form.append("file", file);
    return request(path, { method: "POST", body: form, isForm: true });
  },
};
