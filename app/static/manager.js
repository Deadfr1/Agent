let activeId = null;
let hasQueueSnapshot = false;
let initialSelectionMade = false;
let previousStatuses = new Map();
let pendingAttentionIds = [];
let queueSnapshot = [];
let activeQuoteId = null;
let activeStatus = null;

const managerApp = document.querySelector("#manager-app");
const managerError = document.querySelector("#manager-error");
const managerNotification = document.querySelector("#manager-notification");
const queue = document.querySelector("#conversation-list");
const queueSearch = document.querySelector("#queue-search");
const queueFilter = document.querySelector("#queue-filter");

function statusLabel(status) {
  const labels = {
    open: "Открыто",
    manager_review: "Требует внимания",
    manager_assigned: "В работе",
    closed: "Закрыто",
  };
  return labels[status] || status;
}

function roleLabel(role) {
  const labels = {
    customer: "Клиент",
    agent: "Помощник",
    manager: "Менеджер",
  };
  return labels[role] || "Диалог";
}

function formatTime(value) {
  if (typeof value !== "string") return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("ru-RU", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function formatQuoteAmount(value, currency) {
  if (value === null || value === undefined) return null;
  const [whole, fraction = ""] = String(value).split(".");
  const groupedWhole = whole.replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0");
  const significantFraction = fraction.replace(/0+$/, "");
  const amount = significantFraction
    ? `${groupedWhole},${significantFraction}`
    : groupedWhole;
  return `${amount} ${currency || ""}`.trim();
}

function showNextManagerNotification() {
  const conversationId = pendingAttentionIds[0];
  if (conversationId === undefined) {
    managerNotification.hidden = true;
    return;
  }
  managerNotification.dataset.conversationId = conversationId;
  managerNotification.textContent =
    `Обращение №${conversationId} требует внимания — открыть диалог`;
  managerNotification.hidden = false;
}

managerNotification.addEventListener("click", async () => {
  const conversationId = managerNotification.dataset.conversationId;
  if (!conversationId || pendingAttentionIds[0] !== conversationId) return;
  pendingAttentionIds.shift();
  queueSearch.value = "";
  queueFilter.value = "all";
  renderQueue();
  managerNotification.hidden = true;
  await loadConversation(Number(conversationId));
  showNextManagerNotification();
});

function showManagerError(message) {
  managerError.textContent = message;
  managerError.hidden = !message;
}

function safeStoreProductUrl(value) {
  try {
    if (typeof value !== "string") return null;
    const url = new URL(value);
    if (
      url.protocol !== "https:" ||
      url.hostname !== "store.softline.ru" ||
      url.username ||
      url.password ||
      (url.port && url.port !== "443")
    ) return null;
    return url;
  } catch {
    return null;
  }
}

function renderProductCards(cards) {
  if (!Array.isArray(cards)) return null;
  const validCards = cards.slice(0, 3).filter(
    (card) =>
      card &&
      card.stock_evidence?.status === "in_stock" &&
      card.stock_evidence?.source_url === card.source_url &&
      Array.isArray(card.compatibility) &&
      card.compatibility.length > 0 &&
      safeStoreProductUrl(card.source_url),
  );
  if (!validCards.length) return null;

  const region = document.createElement("section");
  region.className = "product-recommendations";
  region.setAttribute("role", "region");
  region.setAttribute("aria-label", "Рекомендованные товары");
  const list = document.createElement("div");
  list.className = "product-carousel";
  list.setAttribute("role", "list");
  list.tabIndex = 0;
  for (const card of validCards) {
    const item = document.createElement("article");
    item.className = "product-card";
    item.setAttribute("role", "listitem");
    const title = document.createElement("h3");
    title.textContent = typeof card.title === "string" ? card.title : "Товар";
    const link = document.createElement("a");
    link.href = safeStoreProductUrl(card.source_url).href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "Открыть товар";
    item.append(title, link);
    if (typeof card.sku === "string" && card.sku) {
      const sku = document.createElement("p");
      sku.textContent = `Артикул: ${card.sku}`;
      item.append(sku);
    }
    if (card.price !== null && card.price !== undefined && card.currency) {
      const price = document.createElement("p");
      price.textContent = `Цена в каталоге: ${card.price} ${card.currency}`;
      item.append(price);
    }
    if (typeof card.stock_evidence?.text === "string" && card.stock_evidence.text) {
      const stock = document.createElement("p");
      stock.textContent = `Наличие на странице: ${card.stock_evidence.text}`;
      item.append(stock);
    }
    list.append(item);
  }
  region.append(list);
  return region;
}

function renderQueueItem(conversation, existing = null) {
  const button = existing || document.createElement("button");
  if (!existing) {
    button.type = "button";
    button.className = "queue-item";
    button.dataset.conversationId = String(conversation.id);
    button.addEventListener("click", () => loadConversation(conversation.id));
    const icon = document.createElement("span");
    icon.className = "queue-icon";
    const content = document.createElement("span");
    content.className = "queue-item-content";
    const heading = document.createElement("span");
    heading.className = "queue-item-heading";
    heading.append(
      document.createElement("strong"),
      document.createElement("span"),
    );
    const preview = document.createElement("span");
    preview.className = "queue-item-preview";
    const meta = document.createElement("span");
    meta.className = "queue-item-meta";
    meta.append(document.createElement("span"));
    content.append(heading, preview, meta);
    button.append(icon, content, document.createElement("time"));
  }
  const [icon, content, time] = button.children;
  const [heading, preview, meta] = content.children;
  const [title, status] = heading.children;
  const [role] = meta.children;
  title.textContent = `Обращение №${conversation.id}`;
  status.textContent = statusLabel(conversation.status);
  status.className = `status-pill status-${conversation.status}`;
  icon.textContent = conversation.status === "manager_review"
    ? "!"
    : conversation.status === "closed" ? "✓" : "♙";
  icon.className = `queue-icon queue-icon-${conversation.status}`;
  preview.textContent = conversation.latest_message_preview || "Пока нет сообщений";
  role.textContent = conversation.latest_message_role
    ? roleLabel(conversation.latest_message_role)
    : "Новый диалог";
  if (conversation.latest_message_at || conversation.updated_at) {
    time.dateTime = conversation.latest_message_at || conversation.updated_at;
  }
  time.textContent = formatTime(
    conversation.latest_message_at || conversation.updated_at,
  );
  button.classList.toggle(
    "attention-needed",
    conversation.status === "manager_review",
  );
  button.classList.toggle("closed", conversation.status === "closed");
  button.classList.toggle("selected", conversation.id === activeId);
  if (conversation.id === activeId) {
    button.setAttribute("aria-current", "true");
  } else {
    button.removeAttribute("aria-current");
  }
  return button;
}

function renderQueue() {
  const search = queueSearch.value.trim().toLocaleLowerCase();
  const filter = queueFilter.value;
  const filtered = queueSnapshot.filter((conversation) => {
    if (filter === "attention" && conversation.status !== "manager_review") return false;
    if (
      filter === "active" &&
      !["open", "manager_assigned"].includes(conversation.status)
    ) return false;
    if (filter === "closed" && conversation.status !== "closed") return false;
    if (!search) return true;
    const haystack = [
      conversation.id,
      conversation.latest_message_preview,
      roleLabel(conversation.latest_message_role),
      statusLabel(conversation.status),
    ].join(" ").toLocaleLowerCase();
    return haystack.includes(search);
  });
  const existing = new Map(
    Array.from(queue.children, (button) => [button.dataset.conversationId, button]),
  );
  filtered.forEach((conversation, index) => {
    const key = String(conversation.id);
    const button = renderQueueItem(conversation, existing.get(key));
    existing.delete(key);
    const current = queue.children[index];
    if (current !== button) queue.insertBefore(button, current || null);
  });
  for (const staleButton of existing.values()) staleButton.remove();
  const attentionCount = queueSnapshot.filter(
    (conversation) => conversation.status === "manager_review",
  ).length;
  document.querySelector("#queue-count").textContent =
    filter === "all" && !search
      ? `${queueSnapshot.length} обращений, ${attentionCount} требуют внимания`
      : `Показано ${filtered.length} из ${queueSnapshot.length}`;
  const attentionBadge = document.querySelector("#attention-count");
  attentionBadge.textContent = String(attentionCount);
  attentionBadge.hidden = attentionCount === 0;
  for (const button of document.querySelectorAll("[data-queue-filter]")) {
    const selected = button.dataset.queueFilter === filter;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  document.querySelector("#queue-empty").hidden = filtered.length > 0;
}

async function loadQueue() {
  try {
    const response = await fetch("/api/manager/conversations");
    if (!response.ok) throw new Error();
    const conversations = await response.json();
    const newAttentions = hasQueueSnapshot
      ? conversations.filter(
        (conversation) =>
          conversation.status === "manager_review" &&
          previousStatuses.get(String(conversation.id)) !== "manager_review",
      )
      : [];
    for (const conversation of newAttentions) {
      const key = String(conversation.id);
      if (!pendingAttentionIds.includes(key)) pendingAttentionIds.push(key);
    }
    previousStatuses = new Map(
      conversations.map((conversation) => [
        String(conversation.id),
        conversation.status,
      ]),
    );
    queueSnapshot = conversations;
    renderQueue();
    showNextManagerNotification();
    hasQueueSnapshot = true;
    managerApp.hidden = false;
    showManagerError("");
    if (!initialSelectionMade) {
      initialSelectionMade = true;
      const selected = conversations.find(
        (conversation) => conversation.status === "manager_review",
      ) || conversations.find(
        (conversation) => conversation.status !== "closed",
      ) || conversations[0];
      if (selected) await loadConversation(selected.id);
    }
    return true;
  } catch {
    showManagerError("Не удалось загрузить очередь разговоров.");
    return false;
  }
}

function renderQuote(quote) {
  const panel = document.querySelector("#quote-panel");
  const link = document.querySelector("#quote-print-link");
  const items = document.querySelector("#quote-items");
  const total = document.querySelector("#quote-total");
  const context = document.querySelector("#quote-context");
  const approve = document.querySelector("#quote-approve");
  const clarify = document.querySelector("#quote-clarify");
  if (!quote?.print_url) {
    activeQuoteId = null;
    panel.hidden = true;
    items.replaceChildren();
    document.querySelector("#details-title").textContent = "Кратко";
    return;
  }
  activeQuoteId = quote.id;
  document.querySelector("#details-title").textContent = "Черновик заявки";
  panel.hidden = false;
  link.href = quote.print_url;
  items.replaceChildren();
  for (const quoteItem of quote.items || []) {
    const row = document.createElement("article");
    row.className = "quote-item";
    const title = document.createElement("strong");
    title.textContent = quoteItem.title || "Позиция";
    const detail = document.createElement("span");
    const lineTotal = formatQuoteAmount(quoteItem.line_total, quoteItem.currency)
      || "Цена уточняется";
    detail.textContent = `${quoteItem.quantity} шт. · ${lineTotal}`;
    row.append(title, detail);
    if (quoteItem.sku) {
      const sku = document.createElement("small");
      sku.textContent = `${quoteItem.sku} · ${quoteItem.quantity} шт.`;
      row.append(sku);
    }
    items.append(row);
  }
  total.textContent = quote.grand_total
    ? formatQuoteAmount(quote.grand_total, quote.items?.[0]?.currency)
    : "Уточняется менеджером";
  const reviewed = quote.status === "reviewed";
  document.querySelector("#quote-status").textContent = reviewed
    ? "Проверено"
    : "На проверке";
  approve.hidden = reviewed;
  approve.disabled = reviewed || activeStatus === "closed";
  clarify.hidden = reviewed || activeStatus === "closed";
  context.replaceChildren();
  const fieldLabels = {
    organization: "Организация",
    buyer_type: "Покупатель",
    employee_count: "Сотрудников",
    employees: "Сотрудников",
    delivery: "Поставка",
    city: "Город",
    comment: "Комментарий",
    notes: "Комментарий",
  };
  for (const [key, label] of Object.entries(fieldLabels)) {
    const value = quote.buyer_fields?.[key];
    if (typeof value !== "string" && typeof value !== "number") continue;
    if (!String(value).trim()) continue;
    const row = document.createElement("div");
    row.className = "quote-context-row";
    const field = document.createElement("span");
    field.textContent = label;
    const content = document.createElement("strong");
    content.textContent = String(value);
    row.append(field, content);
    context.append(row);
  }
}

function setConversationControls(status) {
  const active = typeof status === "string";
  const assigned = status === "manager_assigned";
  const closed = status === "closed";
  const takeover = document.querySelector("#takeover");
  const replyForm = document.querySelector("#reply-form");
  document.querySelector("#close").disabled = !active || closed;
  takeover.disabled = !active || assigned || closed;
  takeover.textContent = assigned ? "Вы в диалоге" : "Взять разговор";
  document.querySelector("#assistant-state-title").textContent = assigned
    ? "Менеджер подключился к разговору."
    : "Сейчас отвечает помощник.";
  document.querySelector("#assistant-state-hint").textContent = assigned
    ? "Вы можете ответить клиенту напрямую."
    : "Возьмите разговор, чтобы написать клиенту сами.";
  replyForm.hidden = !assigned;
  replyForm.elements.text.disabled = !assigned;
  replyForm.querySelector("button").disabled = !assigned;
}

function renderQuoteMessageCard(quote) {
  const card = document.createElement("section");
  card.className = "quote-message-card";
  const icon = document.createElement("span");
  icon.className = "quote-message-icon";
  icon.textContent = "▤";
  icon.setAttribute("aria-hidden", "true");
  const content = document.createElement("span");
  content.className = "quote-message-copy";
  const title = document.createElement("strong");
  title.textContent = "Черновик заявки";
  const count = document.createElement("span");
  count.textContent = `${quote.items?.length || 0} позиции`;
  content.append(title, count);
  const total = document.createElement("strong");
  total.className = "quote-message-total";
  total.textContent = quote.grand_total
    ? formatQuoteAmount(quote.grand_total, quote.items?.[0]?.currency)
    : "Итог уточняется";
  card.append(icon, content, total);
  return card;
}

async function loadConversation(id) {
  activeId = id;
  renderQueue();
  document.querySelector(
    `#conversation-list [data-conversation-id="${id}"]`,
  )?.scrollIntoView({block: "nearest"});
  try {
    const response = await fetch(`/api/manager/conversations/${id}`);
    if (!response.ok) throw new Error();
    const conversation = await response.json();
    if (activeId !== id) return;
    document.querySelector("#conversation-title").textContent =
      `Обращение №${conversation.id}`;
    const status = document.querySelector("#conversation-status");
    status.textContent = statusLabel(conversation.status);
    status.className = `conversation-status status-${conversation.status}`;
    activeStatus = conversation.status;
    document.querySelector("#conversation-placeholder").hidden = true;
    document.querySelector("#details-placeholder").hidden = true;
    const summary = conversation.summary || {};
    document.querySelector("#summary-request").textContent =
      summary.request || "Запрос не зафиксирован.";
    document.querySelector("#summary-outcome").textContent =
      summary.outcome || "Решение пока не зафиксировано.";
    document.querySelector("#summary-next-action").textContent =
      summary.next_action || "Следующий шаг не указан.";
    document.querySelector("#conversation-summary").hidden = false;
    renderQuote(conversation.quote);
    setConversationControls(conversation.status);

    const transcript = document.querySelector("#transcript");
    const wasNearBottom =
      transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 80;
    const existing = new Map(
      Array.from(transcript.children, (item) => [item.dataset.messageId, item]),
    );
    let quoteCardRendered = false;
    let lastAgentMessage = null;
    conversation.messages.forEach((message, index) => {
      const key = String(message.id);
      let item = existing.get(key);
      if (item) {
        existing.delete(key);
      } else {
        item = document.createElement("article");
      }
      item.className = `message ${message.role}`;
      item.dataset.messageId = key;
      item.replaceChildren();
      const heading = document.createElement("div");
      heading.className = "message-heading";
      const author = document.createElement("strong");
      author.textContent = roleLabel(message.role);
      const timestamp = document.createElement("time");
      timestamp.textContent = formatTime(message.created_at);
      timestamp.dateTime = message.created_at;
      heading.append(author, timestamp);
      const text = document.createElement("div");
      text.className = "message-text";
      text.textContent = message.text;
      item.append(heading, text);
      if (message.show_citations === true) {
        for (const citation of message.citations || []) {
          const url = safeStoreProductUrl(citation.url);
          if (!url) continue;
          const link = document.createElement("a");
          link.href = url.href;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = citation.title || url.hostname;
          link.className = "citation-link";
          item.append(link);
        }
      }
      const cards = renderProductCards(message.product_cards);
      if (cards) item.append(cards);
      if (message.role === "agent") lastAgentMessage = item;
      if (
        conversation.quote &&
        message.id === conversation.quote.preview_message_id
      ) {
        item.append(renderQuoteMessageCard(conversation.quote));
        quoteCardRendered = true;
      }
      const current = transcript.children[index];
      if (current !== item) transcript.insertBefore(item, current || null);
    });
    if (conversation.quote && !quoteCardRendered && lastAgentMessage) {
      lastAgentMessage.append(renderQuoteMessageCard(conversation.quote));
    }
    for (const staleMessage of existing.values()) staleMessage.remove();
    if (wasNearBottom) transcript.scrollTop = transcript.scrollHeight;
    showManagerError("");
  } catch {
    showManagerError("Не удалось загрузить разговор.");
  }
}

function clearConversation() {
  activeQuoteId = null;
  activeStatus = null;
  document.querySelector("#conversation-title").textContent = "Выберите обращение";
  document.querySelector("#conversation-status").textContent = "";
  document.querySelector("#conversation-status").className = "conversation-status";
  document.querySelector("#details-title").textContent = "Кратко";
  document.querySelector("#conversation-placeholder").hidden = false;
  document.querySelector("#details-placeholder").hidden = false;
  document.querySelector("#conversation-summary").hidden = true;
  document.querySelector("#quote-panel").hidden = true;
  document.querySelector("#transcript").replaceChildren();
  setConversationControls(null);
}

queueSearch.addEventListener("input", renderQueue);
for (const button of document.querySelectorAll("[data-queue-filter]")) {
  button.addEventListener("click", () => {
    queueFilter.value = button.dataset.queueFilter;
    renderQueue();
  });
}

document.querySelector("#quote-approve").addEventListener("click", async () => {
  if (!activeId || !activeQuoteId) return;
  try {
    const response = await fetch(
      `/api/manager/conversations/${activeId}/quotes/${activeQuoteId}/approve`,
      {method: "POST"},
    );
    if (!response.ok) throw new Error();
    await loadQueue();
    await loadConversation(activeId);
  } catch {
    showManagerError("Не удалось подтвердить проверку черновика.");
  }
});

document.querySelector("#quote-clarify").addEventListener("click", async () => {
  if (!activeId) return;
  try {
    if (activeStatus !== "manager_assigned") {
      const response = await fetch(
        `/api/manager/conversations/${activeId}/takeover`,
        {method: "POST"},
      );
      if (!response.ok) throw new Error();
      await loadQueue();
      await loadConversation(activeId);
    }
    const input = document.querySelector("#reply-form").elements.text;
    input.value = "Здравствуйте! Уточните, пожалуйста, данные по черновику коммерческого предложения.";
    input.focus();
  } catch {
    showManagerError("Не удалось подготовить сообщение клиенту.");
  }
});

document.querySelector("#takeover").addEventListener("click", async () => {
  if (!activeId) return;
  try {
    const response = await fetch(`/api/manager/conversations/${activeId}/takeover`, {
      method: "POST",
    });
    if (!response.ok) throw new Error();
    await loadQueue();
    await loadConversation(activeId);
  } catch {
    showManagerError("Не удалось взять разговор в работу.");
  }
});

document.querySelector("#reply-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!activeId) return;
  const input = event.currentTarget.elements.text;
  const text = input.value.trim();
  if (!text) return;
  try {
    const response = await fetch(`/api/manager/conversations/${activeId}/messages`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text}),
    });
    if (!response.ok) throw new Error();
    if (input.value.trim() === text) input.value = "";
    await loadConversation(activeId);
    await loadQueue();
  } catch {
    showManagerError("Не удалось отправить ответ.");
  }
});

document.querySelector("#close").addEventListener("click", async () => {
  if (!activeId) return;
  try {
    const response = await fetch(`/api/manager/conversations/${activeId}/close`, {
      method: "POST",
    });
    if (!response.ok) throw new Error();
    activeId = null;
    clearConversation();
    await loadQueue();
  } catch {
    showManagerError("Не удалось закрыть диалог.");
  }
});

async function pollManager() {
  try {
    await loadQueue();
    if (activeId !== null) await loadConversation(activeId);
  } finally {
    window.setTimeout(pollManager, 3000);
  }
}

pollManager();
