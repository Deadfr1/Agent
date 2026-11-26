const form = document.querySelector("#chat-form");
const input = document.querySelector("#chat-input");
const messages = document.querySelector("#messages");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  append("customer", text);
  input.value = "";
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text}),
    });
    if (!response.ok) throw new Error("Не удалось отправить сообщение");
    const data = await response.json();
    append("agent", data.text, data.citations);
    if (data.quote_preview) {
      append(
        "agent",
        data.quote_preview,
        [],
        data.conversation_id,
        data.quote_draft_id,
      );
    }
  } catch (error) {
    append("agent", error.message);
  }
});

function append(role, text, citations = [], conversationId = null, quoteDraftId = null) {
  const item = document.createElement("div");
  item.className = `message ${role}`;
  item.textContent = text;
  for (const citation of citations || []) {
    const url = safeCitationUrl(citation.url);
    if (!url) continue;
    const link = document.createElement("a");
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = citation.title || url.hostname;
    link.className = "citation-link";
    item.append(document.createElement("br"), link);
  }
  if (role === "agent" && conversationId && quoteDraftId) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "Подтвердить передачу менеджеру";
    button.className = "quote-confirm";
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const response = await fetch(
          `/api/conversations/${conversationId}/quotes/${quoteDraftId}/confirm`,
          {method: "POST"},
        );
        if (!response.ok) throw new Error("Не удалось подтвердить черновик");
        button.textContent = "Передано менеджеру";
      } catch (error) {
        button.disabled = false;
        append("agent", error.message);
      }
    });
    item.append(document.createElement("br"), button);
  }
  messages.append(item);
}

function safeCitationUrl(value) {
  try {
    if (typeof value !== "string") return null;
    const authority = value.match(/^https:\/\/([^/?#]*)/i)?.[1];
    const url = new URL(value);
    if (
      url.protocol !== "https:" ||
      url.username ||
      url.password ||
      authority?.includes("@") ||
      (url.port && url.port !== "443")
    ) return null;
    if (url.hostname === "docs.softline.com") {
      return url.pathname === "/ru-ru" || url.pathname.startsWith("/ru-ru/")
        ? url
        : null;
    }
    return url.hostname === "store.softline.ru" ? url : null;
  } catch {
    return null;
  }
}
