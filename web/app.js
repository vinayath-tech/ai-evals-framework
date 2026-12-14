// Chat page behaviour: send questions to /api/chat and show the answers.
//
// Answers are always inserted with textContent, never innerHTML, so text
// from the agent is shown as text and can never run as HTML or script.

const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
const messagesBox = document.getElementById("messages");
const form = document.getElementById("chat-form");
const questionBox = document.getElementById("question");
const sendButton = document.getElementById("send-button");
const resetButton = document.getElementById("reset-button");
const suggestions = document.getElementById("suggestions");

// Friendly names for the tool list shown under each answer.
const TOOL_LABELS = {
  search_products: "product search",
  get_product: "product details",
  check_stock: "stock check",
  get_reviews: "reviews",
  search_policies: "policy search",
  get_policy_section: "policy section",
  list_policies: "policy list",
};

function addMessage(role, text, extraClass) {
  const wrapper = document.createElement("div");
  wrapper.className = "message " + role;
  if (extraClass) {
    wrapper.classList.add(extraClass);
  }
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = text;
  wrapper.appendChild(bubble);
  messagesBox.appendChild(wrapper);
  messagesBox.scrollTop = messagesBox.scrollHeight;
  return wrapper;
}

function addToolNote(messageElement, toolNames) {
  if (toolNames.length === 0) {
    return;
  }
  // Show each tool once, in the order first used.
  const labels = [];
  for (const name of toolNames) {
    const label = TOOL_LABELS[name] || name;
    if (!labels.includes(label)) {
      labels.push(label);
    }
  }
  const note = document.createElement("div");
  note.className = "tools-used";
  note.textContent = "Looked up: " + labels.join(", ");
  messageElement.appendChild(note);
}

function setBusy(busy) {
  sendButton.disabled = busy;
  resetButton.disabled = busy;
  questionBox.disabled = busy;
}

async function postJson(url, data) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
    body: JSON.stringify(data),
  });
  // A 401 means the session expired or was revoked: reloading "/" shows
  // the "you need an access link" page.
  if (response.status === 401) {
    window.location.href = "/";
    return null;
  }
  let body = {};
  try {
    body = await response.json();
  } catch (error) {
    body = { error: "Unexpected response from the server." };
  }
  return { ok: response.ok, body: body };
}

async function sendQuestion(question) {
  question = question.trim();
  if (question === "") {
    return;
  }

  suggestions.classList.add("hidden");
  addMessage("user", question);
  questionBox.value = "";
  setBusy(true);
  const thinking = addMessage("assistant", "Looking that up…", "thinking");

  try {
    const result = await postJson("/api/chat", { question: question });
    thinking.remove();
    if (result === null) {
      return;
    }
    if (result.ok) {
      const message = addMessage("assistant", result.body.answer);
      addToolNote(message, result.body.tools || []);
    } else {
      addMessage("assistant", result.body.error || "Something went wrong.", "error-message");
    }
  } catch (error) {
    thinking.remove();
    addMessage("assistant", "Could not reach the server. Check it is still running.", "error-message");
  } finally {
    setBusy(false);
    questionBox.focus();
  }
}

form.addEventListener("submit", function (event) {
  event.preventDefault();
  sendQuestion(questionBox.value);
});

// Enter sends; Shift+Enter adds a new line.
questionBox.addEventListener("keydown", function (event) {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendQuestion(questionBox.value);
  }
});

for (const chip of document.querySelectorAll(".chip")) {
  chip.addEventListener("click", function () {
    sendQuestion(chip.textContent);
  });
}

resetButton.addEventListener("click", async function () {
  const result = await postJson("/api/reset", {});
  if (result === null) {
    return;
  }
  messagesBox.replaceChildren();
  addMessage("assistant", "New conversation started. What would you like to know?");
  suggestions.classList.remove("hidden");
});

questionBox.focus();
