const form = document.querySelector("#chat-form");
const input = document.querySelector("#chat-input");
const messages = document.querySelector("#messages");
const chatError = document.querySelector("#chat-error");
const carouselTemplate = document.querySelector("#product-carousel-template");
const welcomeMessage = document.querySelector("#welcome-message");
const quickActions = document.querySelector("#quick-actions");

let historyRequest = null;
let pendingQuote = null;
const pendingResponses = new Set();

function showChatError(message) {
  chatError.textContent = message;
  chatError.hidden = !message;
}

function updateQuickActions(mode) {
  const actions = mode === "quote"
    ? [
      ["Юридическое лицо", "Покупатель — юридическое лицо."],
      ["ИП", "Покупатель — индивидуальный предприниматель (ИП)."],
      ["Изменить количество", "Хочу изменить количество в черновике коммерческого предложения."],
    ]
    : mode === "default"
      ? [
        ["Подобрать товар", "Помогите подобрать товар и задайте нужные уточняющие вопросы."],
        ["Доставка и оплата", "Подскажите условия доставки и оплаты."],
        ["Подготовить КП", "Хочу подготовить коммерческое предложение. Помогите определить товары и нужные данные."],
      ]
      : [];
  quickActions.replaceChildren();
  for (const [label, prompt] of actions) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.prompt = prompt;
    button.textContent = label;
    quickActions.append(button);
  }
  quickActions.hidden = actions.length === 0;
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

function safeProductUrl(value) {
  const url = safeCitationUrl(value);
  return url?.hostname === "store.softline.ru" ? url : null;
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
      safeProductUrl(card.source_url),
  );
  if (!validCards.length) return null;

  const region = carouselTemplate.content.firstElementChild.cloneNode(true);
  const list = region.querySelector(".product-carousel");
  for (const card of validCards) {
    const item = document.createElement("article");
    item.className = "product-card";
    item.setAttribute("role", "listitem");

    const title = document.createElement("h3");
    title.textContent = typeof card.title === "string" ? card.title : "Товар";
    const link = document.createElement("a");
    link.href = safeProductUrl(card.source_url).href;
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
    if (card.available === true) {
      const availability = document.createElement("p");
      availability.textContent = "В фиде отмечен как доступный";
      item.append(availability);
    }
    if (typeof card.reason === "string" && card.reason) {
      const reason = document.createElement("p");
      reason.textContent = card.reason;
      item.append(reason);
    }
    if (typeof card.stock_evidence?.text === "string" && card.stock_evidence.text) {
      const stock = document.createElement("p");
      stock.textContent = `Наличие на странице: ${card.stock_evidence.text}`;
      item.append(stock);
    }
    if (typeof card.stock_evidence?.checked_at === "string") {
      const checked = document.createElement("p");
      checked.textContent = `Проверено: ${card.stock_evidence.checked_at}`;
      item.append(checked);
    }
    list.append(item);
  }
  return region;
}

function formatQuoteAmount(value, currency) {
  if (value === null || value === undefined) return "Цена уточняется";
  const [whole, fraction = ""] = String(value).split(".");
  const groupedWhole = whole.replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0");
  const significantFraction = fraction.replace(/0+$/, "");
  const amount = significantFraction
    ? `${groupedWhole},${significantFraction}`
    : groupedWhole;
  return `${amount} ${currency || ""}`.trim();
}

function renderQuoteCard(details) {
  const card = document.createElement("section");
  card.className = "chat-quote-card";
  const header = document.createElement("div");
  header.className = "chat-quote-heading";
  const icon = document.createElement("span");
  icon.className = "chat-quote-icon";
  icon.textContent = "▤";
  icon.setAttribute("aria-hidden", "true");
  const title = document.createElement("strong");
  title.textContent = "Черновик заявки";
  const count = document.createElement("span");
  count.textContent = `${details.items?.length || 0} позиции`;
  header.append(icon, title, count);
  const items = document.createElement("div");
  items.className = "chat-quote-items";
  for (const quoteItem of details.items || []) {
    const row = document.createElement("div");
    row.className = "chat-quote-item";
    const product = document.createElement("span");
    product.textContent = `${quoteItem.title || "Позиция"} · ${quoteItem.quantity} шт.`;
    const price = document.createElement("strong");
    price.textContent = formatQuoteAmount(
      quoteItem.line_total,
      quoteItem.currency,
    );
    row.append(product, price);
    items.append(row);
  }
  const total = document.createElement("div");
  total.className = "chat-quote-total";
  const totalLabel = document.createElement("span");
  totalLabel.textContent = "Предварительный итог";
  const totalAmount = document.createElement("strong");
  totalAmount.textContent = formatQuoteAmount(
    details.grand_total,
    details.items?.[0]?.currency,
  );
  total.append(totalLabel, totalAmount);
  card.append(header, items, total);

  if (details.status === "pending") {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "quote-confirm";
    button.textContent = "Подтвердить заявку";
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const response = await fetch(
          `/api/conversations/${details.conversation_id}/quotes/${details.id}/confirm`,
          {method: "POST"},
        );
        if (!response.ok) throw new Error("Не удалось подтвердить черновик");
        pendingQuote = null;
        await loadHistory();
      } catch (error) {
        button.disabled = false;
        showChatError(error.message);
      }
    });
    card.append(button);
  } else {
    const status = document.createElement("p");
    status.className = "chat-quote-status";
    status.textContent = details.status === "reviewed"
      ? "Черновик проверен менеджером."
      : "Передано менеджеру на проверку.";
    card.append(status);
  }
  return card;
}

function renderMessage(message, item) {
  item.className = `message ${message.role}`;
  item.dataset.messageId = String(message.id);
  item.replaceChildren();

  const text = document.createElement("div");
  text.className = "message-text";
  const body = typeof message.text === "string" && message.text
    ? message.text
    : message.quote_details
      ? "Черновик подготовлен. Проверьте позиции и предварительную сумму."
      : "";
  const reference = /((?:вот\s+)?ссылка\s+на\s+(?:товар|продукт):\s*)([^\r\n]+)/i.exec(body);
  if (!reference) {
    text.textContent = body;
  } else {
    const label = reference[2].trim();
    const normalizedLabel = label
      .toLocaleLowerCase()
      .replace(/[^a-zа-яё0-9]+/gi, " ")
      .trim();
    const matchingCitation = (message.citations || [])
      .map((citation) => ({
        citation,
        url: safeProductUrl(citation.url),
        title: typeof citation.title === "string"
          ? citation.title.toLocaleLowerCase().replace(/[^a-zа-яё0-9]+/gi, " ").trim()
          : "",
      }))
      .filter(({url, title}) =>
        url &&
        normalizedLabel &&
        (title === normalizedLabel || title.startsWith(`${normalizedLabel} `)),
      )
      .sort((left, right) => left.title.length - right.title.length)[0];
    text.append(
      document.createTextNode(body.slice(0, reference.index)),
      document.createTextNode(reference[1]),
    );
    if (matchingCitation) {
      const link = document.createElement("a");
      link.href = matchingCitation.url.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = label;
      text.append(link);
    } else {
      text.append(document.createTextNode(label));
    }
    text.append(document.createTextNode(
      body.slice(reference.index + reference[0].length),
    ));
  }
  item.append(text);
  if (message.quote_details) item.append(renderQuoteCard(message.quote_details));

  const cards = renderProductCards(message.product_cards);
  if (cards) item.append(cards);

  if (!message.quote_details &&
    pendingQuote &&
    message.role === "agent" &&
    message.text === pendingQuote.preview
  ) {
    appendQuoteConfirmation(
      item,
      pendingQuote.conversationId,
      pendingQuote.quoteDraftId,
    );
  }
}

async function loadHistory() {
  if (historyRequest) return historyRequest;
  historyRequest = (async () => {
    try {
      const response = await fetch("/api/chat/history");
      if (!response.ok) throw new Error("Не удалось восстановить переписку.");
      const history = await response.json();
      const quoteMessage = [...history].reverse().find(
        (message) => message.quote_details?.status === "pending",
      );
      pendingQuote = quoteMessage
        ? {
          conversationId: quoteMessage.quote_details.conversation_id,
          quoteDraftId: quoteMessage.quote_details.id,
          preview: quoteMessage.text,
        }
        : null;
      updateQuickActions(
        quoteMessage ? "quote" : history.length === 0 ? "default" : "none",
      );
      const wasNearBottom =
        messages.scrollHeight - messages.scrollTop - messages.clientHeight < 80;
      const existing = new Map(
        Array.from(messages.children, (item) => [item.dataset.messageId, item]),
      );
      const ordered = [];
      for (const message of history) {
        const key = String(message.id);
        const item = existing.get(key) || document.createElement("div");
        renderMessage(message, item);
        ordered.push(item);
      }
      messages.replaceChildren(
        ...(ordered.length ? ordered : welcomeMessage ? [welcomeMessage] : []),
        ...pendingResponses,
      );
      if (wasNearBottom) messages.scrollTop = messages.scrollHeight;
      showChatError("");
    } catch (error) {
      showChatError(error.message);
    }
  })();
  try {
    await historyRequest;
  } finally {
    historyRequest = null;
  }
}

async function pollHistory() {
  if (!pendingResponses.size) await loadHistory();
  window.setTimeout(pollHistory, 3000);
}

input.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  form.requestSubmit();
});

quickActions.addEventListener("click", (event) => {
  const action = event.target.closest("[data-prompt]");
  if (!action || typeof action.dataset.prompt !== "string") return;
  input.value = action.dataset.prompt;
  quickActions.hidden = true;
  form.requestSubmit();
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  quickActions.hidden = true;
  showChatError("");
  const customerMessage = document.createElement("div");
  renderMessage(
    {id: `pending-customer-${Date.now()}`, role: "customer", text},
    customerMessage,
  );
  const pendingMessage = document.createElement("div");
  renderMessage({
    id: `pending-response-${Date.now()}`,
    role: "agent",
    text: "Секунду, проверяю информацию…",
  }, pendingMessage);
  pendingMessage.setAttribute("role", "status");
  messages.append(customerMessage, pendingMessage);
  pendingResponses.add(pendingMessage);
  messages.scrollTop = messages.scrollHeight;
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text}),
    });
    if (!response.ok) throw new Error("Не удалось отправить сообщение.");
    const data = await response.json();
    if (data.quote_preview && data.quote_draft_id) {
      pendingQuote = {
        conversationId: data.conversation_id,
        quoteDraftId: data.quote_draft_id,
        preview: data.quote_preview,
      };
    }
    pendingResponses.delete(pendingMessage);
    pendingMessage.remove();
    const reply = document.createElement("div");
    renderMessage({
      ...data,
      id: `pending-agent-${Date.now()}`,
      role: "agent",
    }, reply);
    messages.append(reply);
    messages.scrollTop = messages.scrollHeight;
    await loadHistory();
  } catch (error) {
    pendingResponses.delete(pendingMessage);
    customerMessage.remove();
    pendingMessage.remove();
    if (!input.value) input.value = text;
    await loadHistory();
    showChatError(error.message);
  }
});

pollHistory();
