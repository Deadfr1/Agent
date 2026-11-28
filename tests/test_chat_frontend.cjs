const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync("app/static/app.js", "utf8");

function createNode(tagName = "div") {
  const node = {
    tagName: tagName.toUpperCase(),
    dataset: {},
    children: [],
    attributes: {},
    className: "",
    hidden: false,
    eventHandlers: {},
    addEventListener(name, handler) {
      this.eventHandlers[name] = handler;
    },
    append(...children) {
      for (const child of children) {
        child.parentNode = this;
        this.children.push(child);
      }
    },
    replaceChildren(...children) {
      this.children = [];
      this.append(...children);
    },
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter(
        (child) => child !== this,
      );
      this.parentNode = null;
    },
  };
  Object.defineProperty(node, "textContent", {
    get() {
      return this.value ?? this.children.map((child) => child.textContent).join("");
    },
    set(value) {
      this.value = String(value);
      this.children = [];
    },
  });
  return node;
}

function descendants(node) {
  return [node, ...node.children.flatMap(descendants)];
}

function createHarness(postFetch, history = []) {
  const formHandlers = {};
  const inputHandlers = {};
  const quickActionHandlers = {};
  const form = {
    addEventListener: (name, handler) => { formHandlers[name] = handler; },
    requestSubmitCount: 0,
    requestSubmit() {
      this.requestSubmitCount += 1;
      this.lastSubmission = formHandlers.submit({preventDefault() {}});
    },
  };
  const input = {
    value: "",
    addEventListener: (name, handler) => { inputHandlers[name] = handler; },
  };
  const messages = createNode("section");
  messages.scrollHeight = 0;
  messages.scrollTop = 0;
  messages.clientHeight = 0;
  const welcomeMessage = createNode();
  welcomeMessage.dataset.messageId = "welcome";
  const chatError = createNode("p");
  const quickActions = createNode("div");
  const carouselTemplate = {content: {firstElementChild: null}};
  const elements = new Map([
    ["#chat-form", form],
    ["#chat-input", input],
    ["#messages", messages],
    ["#chat-error", chatError],
    ["#quick-actions", quickActions],
    ["#welcome-message", welcomeMessage],
    ["#product-carousel-template", carouselTemplate],
  ]);
  const document = {
    querySelector: (selector) => elements.get(selector),
    createElement: (tagName) => createNode(tagName),
    createTextNode: (text) => {
      const node = createNode("#text");
      node.textContent = text;
      return node;
    },
  };
  const fetch = (url, options) => {
    if (url === "/api/chat/history") {
      return Promise.resolve({ok: true, json: async () => history});
    }
    return postFetch(url, options);
  };
  vm.runInNewContext(source, {
    document,
    fetch,
    window: {setTimeout: () => 0},
    URL,
    Map,
    Array,
    Error,
  });
  return {
    form,
    formHandlers,
    input,
    inputHandlers,
    quickActionHandlers: quickActions.eventHandlers,
    messages,
    welcomeMessage,
  };
}

test("quick actions submit a useful product-discovery prompt", async () => {
  const requests = [];
  const {form, quickActionHandlers} = createHarness(async (url, options) => {
    requests.push({url, body: JSON.parse(options.body)});
    return {
      ok: true,
      json: async () => ({
        text: "На каких устройствах будет использоваться продукт?",
        citations: [],
        show_citations: false,
        product_cards: [],
      }),
    };
  });
  const button = {
    dataset: {
      prompt: "Помогите подобрать товар и задайте нужные уточняющие вопросы.",
    },
  };

  quickActionHandlers.click({target: {closest: () => button}});
  await form.lastSubmission;

  assert.deepEqual(requests, [{
    url: "/api/chat",
    body: {text: "Помогите подобрать товар и задайте нужные уточняющие вопросы."},
  }]);
});

test("the welcome greeting remains visible when history is empty", async () => {
  const {messages, welcomeMessage} = createHarness(() => {
    throw new Error("Unexpected request");
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(messages.children, [welcomeMessage]);
});

test("Enter submits while Shift+Enter leaves the textarea unchanged", () => {
  const {form, inputHandlers} = createHarness(() => {
    throw new Error("Unexpected request");
  });
  let enterPrevented = false;
  inputHandlers.keydown({
    key: "Enter",
    shiftKey: false,
    isComposing: false,
    preventDefault() { enterPrevented = true; },
  });
  assert.equal(enterPrevented, true);
  assert.equal(form.requestSubmitCount, 1);

  let shiftEnterPrevented = false;
  inputHandlers.keydown({
    key: "Enter",
    shiftKey: true,
    isComposing: false,
    preventDefault() { shiftEnterPrevented = true; },
  });
  assert.equal(shiftEnterPrevented, false);
  assert.equal(form.requestSubmitCount, 1);
});

test("submission clears the textarea immediately and restores it on failure", async () => {
  const {form, formHandlers, input} = createHarness(() =>
    Promise.reject(new Error("offline")),
  );
  input.value = "Проверьте товар";

  const submission = formHandlers.submit({preventDefault() {}});

  assert.equal(input.value, "");
  await submission;
  assert.equal(input.value, "Проверьте товар");
});

test("submission shows the user message and progress before the reply arrives", async () => {
  let resolvePost;
  const {form, formHandlers, input, messages} = createHarness(
    () => new Promise((resolve) => { resolvePost = resolve; }),
  );
  await new Promise((resolve) => setImmediate(resolve));
  input.value = "Помогите подобрать товар";

  const submission = formHandlers.submit({preventDefault() {}});

  const visibleText = messages.children.map((message) => message.textContent);
  assert.ok(visibleText.includes("Помогите подобрать товар"));
  assert.ok(visibleText.some((text) => text.toLowerCase().includes("проверяю")));
  assert.equal(input.value, "");

  resolvePost({
    ok: true,
    json: async () => ({
      text: "Уточню один параметр.",
      citations: [],
      show_citations: false,
      product_cards: [],
    }),
  });
  await submission;
});

test("a product reference is one inline link instead of a citation list", async () => {
  const productUrl = "https://store.softline.ru/astralinux/smolensk/";
  const history = [{
    id: 8,
    role: "agent",
    text: "Ссылка на товар: Astra Linux Special Edition",
    show_citations: true,
    citations: [
      {
        title: "Панорама для ОС Astra Linux Special Edition",
        url: "https://store.softline.ru/panorama/for-astra/",
      },
      {
        title: "Astra Linux Special Edition 1.8 Смоленск",
        url: productUrl,
      },
      {
        title: "Другой товар",
        url: "https://store.softline.ru/other/product/",
      },
    ],
  }];
  const {messages} = createHarness(() => {
    throw new Error("Unexpected request");
  }, history);

  await new Promise((resolve) => setImmediate(resolve));

  const message = messages.children[0];
  const links = descendants(message).filter((node) => node.tagName === "A");
  assert.equal(links.length, 1);
  assert.equal(links[0].href, productUrl);
  assert.equal(links[0].textContent, "Astra Linux Special Edition");
});

test("quote amounts omit insignificant decimal zeros and group thousands", async () => {
  const history = [{
    id: 21,
    role: "agent",
    text: "Подготовил черновик.",
    quote_details: {
      id: 4,
      conversation_id: 2,
      status: "pending",
      items: [{
        title: "License",
        quantity: 1,
        line_total: "15000.0000",
        currency: "RUR",
      }],
      grand_total: "15000.0000",
    },
  }];
  const {messages} = createHarness(() => {
    throw new Error("Unexpected request");
  }, history);

  await new Promise((resolve) => setImmediate(resolve));

  const card = descendants(messages.children[0]).find(
    (node) => node.className === "chat-quote-card",
  );
  assert.equal(card.children[1].children[0].children[1].textContent, "15\u00a0000 RUR");
  assert.equal(card.children[2].children[1].textContent, "15\u00a0000 RUR");
});

test("the assistant answer appears before its quote card", async () => {
  const answer = "Подготовил черновик. Проверьте позиции.";
  const history = [{
    id: 22,
    role: "agent",
    text: answer,
    quote_details: {
      id: 5,
      conversation_id: 2,
      status: "pending",
      items: [],
      grand_total: null,
    },
  }];
  const {messages} = createHarness(() => {
    throw new Error("Unexpected request");
  }, history);

  await new Promise((resolve) => setImmediate(resolve));

  const message = messages.children[0];
  assert.equal(message.children[0].textContent, answer);
  assert.equal(message.children[1].className, "chat-quote-card");
  assert.equal(
    descendants(message).filter((node) => node.className === "citation-link").length,
    0,
  );
});
