let activeId = null;

async function loadQueue() {
  const response = await fetch("/api/manager/conversations");
  if (!response.ok) return;
  const conversations = await response.json();
  const queue = document.querySelector("#queue");
  queue.replaceChildren();
  for (const conversation of conversations) {
    const button = document.createElement("button");
    button.textContent = `#${conversation.id} ${conversation.status}`;
    button.addEventListener("click", () => loadConversation(conversation.id));
    queue.append(button);
  }
}

async function loadConversation(id) {
  activeId = id;
  const response = await fetch(`/api/manager/conversations/${id}`);
  if (!response.ok) return;
  const conversation = await response.json();
  const transcript = document.querySelector("#transcript");
  transcript.replaceChildren();
  for (const message of conversation.messages) {
    const item = document.createElement("div");
    item.textContent = `${message.role}: ${message.text}`;
    transcript.append(item);
  }
}

document.querySelector("#takeover").addEventListener("click", async () => {
  if (activeId) await fetch(`/api/manager/conversations/${activeId}/takeover`, {method: "POST"});
});

document.querySelector("#reply-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!activeId) return;
  const input = event.currentTarget.elements.text;
  const text = input.value.trim();
  if (!text) return;
  await fetch(`/api/manager/conversations/${activeId}/messages`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({text}),
  });
  input.value = "";
  await loadConversation(activeId);
});

document.querySelector("#close").addEventListener("click", async () => {
  if (!activeId) return;
  await fetch(`/api/manager/conversations/${activeId}/close`, {method: "POST"});
  await loadQueue();
});

loadQueue();
