(() => {
	const threads = new Map();
	let registered = false;
	const composeState = {
		generating: false,
		connected: true,
		writable: true,
		waiting: false,
		draft: false,
		hasThread: false,
		buttonId: "chat_compose_action",
	};
	function jumpButton(host) {
		const stage = host?.closest(".nb-chat-stage") || host?.parentElement;
		if (!stage) return null;
		let button = stage.querySelector(".nb-jump-latest");
		if (!button) {
			button = document.createElement("button");
			button.type = "button";
			button.className = "nb-jump-latest";
			button.textContent = "↓ 有新内容";
			button.addEventListener("click", () => {
				const state = [...threads.values()].find((item) =>
					item.el.classList.contains("is-active"),
				);
				if (state) {
					state.followBottom = true;
					state.el.scrollTop = state.el.scrollHeight;
				}
				button.classList.remove("is-visible");
			});
			stage.append(button);
		}
		return button;
	}

	function refreshJumpButton(state) {
		const active = state.el.classList.contains("is-active");
		const button = jumpButton(state.el.closest(".nb-chat-stage")?.querySelector(".nb-chat-host"));
		if (!button) return;
		const behind = state.el.scrollHeight - state.el.scrollTop - state.el.clientHeight > 120;
		button.classList.toggle("is-visible", active && behind && !state.followBottom);
	}

	function isNearBottom(el) {
		return el.scrollHeight - el.scrollTop - el.clientHeight < 72;
	}
	function scrollToBottom(el) {
		requestAnimationFrame(() => {
			el.scrollTop = el.scrollHeight;
		});
	}
	function formatElapsed(seconds) {
		const total = Math.max(0, Math.floor(seconds || 0));
		const minutes = Math.floor(total / 60);
		const rest = total % 60;
		return minutes
			? minutes + "m " + String(rest).padStart(2, "0") + "s"
			: total + "s";
	}
	function refreshProcessTimers() {
		document
			.querySelectorAll(".nb-process-card.is-live[data-started-at]")
			.forEach((card) => {
				const startedAt = Number(card.getAttribute("data-started-at") || "");
				const state = card.querySelector(".nb-process-state");
				if (!state || !Number.isFinite(startedAt)) return;
				state.textContent =
					"running " + formatElapsed(Date.now() / 1000 - startedAt);
			});
	}
	function getHost(id) {
		return document.getElementById(id || "chat_renderer_host");
	}
	function getPlaceholder(id) {
		return document.getElementById(id || "chat_renderer_placeholder");
	}
	function ensureThread(sid, host) {
		let state = threads.get(sid);
		if (state) return state;
		const el = document.createElement("section");
		el.className = "nb-thread";
		el.dataset.sid = sid;
		host.appendChild(el);
		state = { el: el, scrollTop: 0, followBottom: true, streamEl: null };
		// 用户自己滚动时停止跟随，并让「有新内容」浮标接管
		el.addEventListener(
			"scroll",
			() => {
				state.followBottom = isNearBottom(el);
				refreshJumpButton(state);
			},
			{ passive: true },
		);
		threads.set(sid, state);
		return state;
	}
	function setStartupWait(host, text, visible) {
		if (!host) return;
		const stage = host.closest(".nb-chat-stage") || host.parentElement;
		if (!stage) return;
		let wait = stage.querySelector(":scope > .nb-startup-wait");
		if (!visible) {
			if (wait) wait.remove();
			return;
		}
		if (!wait) {
			wait = document.createElement("div");
			wait.className = "nb-startup-wait";
			stage.appendChild(wait);
		}
		wait.textContent = text || "首轮启动中 ⌛";
	}
	function setPlaceholder(el, text, visible) {
		if (!el) return;
		el.textContent = text || "选择一个 Session";
		el.style.display = visible ? "flex" : "none";
	}
	function saveState(state) {
		if (!state || !state.el || !state.el.classList.contains("is-active"))
			return;
		state.followBottom = isNearBottom(state.el);
		state.scrollTop = state.el.scrollTop;
	}
	function switchThread(placeholder, sid, text) {
		threads.forEach((state) => {
			saveState(state);
			state.el.classList.remove("is-active");
		});
		if (!sid) {
			setPlaceholder(placeholder, text, true);
			return;
		}
		const state = threads.get(sid);
		if (!state) {
			setPlaceholder(placeholder, text || "正在加载 Session...", true);
			return;
		}
		state.el.classList.add("is-active");
		setPlaceholder(placeholder, "", false);
		requestAnimationFrame(() => {
			state.el.scrollTop = state.scrollTop || state.el.scrollHeight;
		});
	}
	function parseHtml(html) {
		return new DOMParser().parseFromString(html || "", "text/html").body;
	}
	function markdownContent(raw) {
		const parsed = parseHtml(marked.parse(raw || ""));
		const allowed = new Set([
			"A",
			"BLOCKQUOTE",
			"BR",
			"CODE",
			"DEL",
			"EM",
			"H1",
			"H2",
			"H3",
			"H4",
			"H5",
			"H6",
			"HR",
			"LI",
			"OL",
			"P",
			"PRE",
			"STRONG",
			"TABLE",
			"TBODY",
			"TD",
			"TH",
			"THEAD",
			"TR",
			"UL",
		]);
		for (const element of Array.from(parsed.querySelectorAll("*"))) {
			if (!allowed.has(element.tagName)) {
				element.replaceWith(document.createTextNode(element.textContent || ""));
				continue;
			}
			const link =
				element.tagName === "A" ? element.getAttribute("href") : null;
			for (const attribute of Array.from(element.attributes))
				element.removeAttribute(attribute.name);
			if (link && /^(https?:\/\/|mailto:|#)/i.test(link)) {
				element.setAttribute("href", link);
				element.setAttribute("rel", "noreferrer");
			}
		}
		return Array.from(parsed.childNodes);
	}
	function looksLikeHtmlPreview(raw) {
		if (!raw || raw.indexOf("```") !== -1) return false;
		return (
			/<\s*(?:!doctype|html|head|body|style|script|iframe|svg|canvas|meta|link)\b/i.test(
				raw,
			) ||
			/^\s*<\s*[a-zA-Z][\w:-]*\b[\s\S]*<\/\s*[a-zA-Z][\w:-]*\s*>\s*$/.test(raw)
		);
	}
	function renderStreamBody(body, raw) {
		if (!body) return;
		if (looksLikeHtmlPreview(raw)) {
			body.classList.add("nb-raw-html-stream");
			body.textContent = raw || "";
			return;
		}
		body.classList.remove("nb-raw-html-stream");
		if (typeof marked !== "undefined") {
			body.replaceChildren(...markdownContent(raw));
			return;
		}
		body.textContent = raw || "";
	}
	function appendHtml(state, html) {
		const active = state.el.classList.contains("is-active");
		const keepBottom = active && isNearBottom(state.el);
		if (state.streamEl && state.streamEl.isConnected) state.streamEl.remove();
		const box = parseHtml(html);
		while (box.firstChild) state.el.appendChild(box.firstChild);
		state.streamEl = null;
		if (active && (keepBottom || state.followBottom)) scrollToBottom(state.el);
		refreshJumpButton(state);
	}
	function patchToken(state, token, turnId) {
		const active = state.el.classList.contains("is-active");
		const keepBottom = active && isNearBottom(state.el);
		if (!state.streamEl || !state.streamEl.isConnected) {
			const selector = turnId
				? '.nb-turn[data-turn-id="' +
					CSS.escape(String(turnId)) +
					'"] .nb-msg-assistant:last-child'
				: "";
			const existing = selector ? state.el.querySelector(selector) : null;
			if (existing) {
				const body = existing.querySelector(".nb-msg-body");
				existing.dataset.streaming = "1";
				existing.dataset.rawText = body ? body.textContent || "" : "";
				if (body) body.classList.add("nb-streaming");
				state.streamEl = existing;
			} else {
				const msg = document.createElement("article");
				msg.className = "nb-msg nb-msg-assistant";
				msg.dataset.streaming = "1";
				if (turnId) msg.dataset.turnId = String(turnId);
				const meta = document.createElement("div");
				meta.className = "nb-msg-meta";
				meta.textContent = "Assistant";
				const body = document.createElement("div");
				body.className = "nb-msg-body nb-streaming";
				msg.appendChild(meta);
				msg.appendChild(body);
				state.el.appendChild(msg);
				state.streamEl = msg;
			}
		}
		const body = state.streamEl.querySelector(".nb-msg-body");
		if (token) {
			state.streamEl.dataset.rawText =
				(state.streamEl.dataset.rawText || "") + token;
		}
		if (!state.streamEl.dataset.rafPending) {
			state.streamEl.dataset.rafPending = "1";
			requestAnimationFrame(() => {
				if (state.streamEl && state.streamEl.isConnected) {
					delete state.streamEl.dataset.rafPending;
					const raw = state.streamEl.dataset.rawText || "";
					renderStreamBody(body, raw);
				}
			});
		}
		if (active && (keepBottom || state.followBottom)) scrollToBottom(state.el);
	}
	function finalizeMessage(state, html) {
		const active = state.el.classList.contains("is-active");
		const keepBottom = active && isNearBottom(state.el);
		const current =
			state.streamEl && state.streamEl.isConnected
				? state.streamEl
				: state.el.querySelector('[data-streaming="1"]');
		if (html) {
			const box = parseHtml(html);
			const nextNode = box.firstElementChild;
			if (current && nextNode) {
				current.replaceWith(nextNode);
			} else if (current) {
				current.remove();
			} else {
				appendHtml(state, html);
				return;
			}
			state.streamEl = null;
			if (active && (keepBottom || state.followBottom)) {
				requestAnimationFrame(() => {
					requestAnimationFrame(() => {
						state.el.scrollTop = state.el.scrollHeight;
					});
				});
			}
			return;
		}
		if (current && current.dataset.rawText) {
			const body = current.querySelector(".nb-msg-body");
			if (body) {
				delete current.dataset.rafPending;
				current.removeAttribute("data-streaming");
				body.classList.remove("nb-streaming");
				renderStreamBody(body, current.dataset.rawText);
			}
		} else if (current) {
			current.remove();
		}
		state.streamEl = null;
		if (active && (keepBottom || state.followBottom)) {
			requestAnimationFrame(() => {
				requestAnimationFrame(() => {
					state.el.scrollTop = state.el.scrollHeight;
				});
			});
		}
	}
	function removeThread(sid, placeholder) {
		const state = threads.get(sid);
		if (!state) return;
		const wasActive = state.el.classList.contains("is-active");
		state.el.remove();
		threads.delete(sid);
		if (wasActive) setPlaceholder(placeholder, "选择一个 Session", true);
	}
	function autosizeComposer() {
		const textarea = document.getElementById("chat_draft");
		if (!textarea || textarea.dataset.bound === "1") return;
		textarea.dataset.bound = "1";
		const sync = () => {
			textarea.style.height = "0px";
			textarea.style.height = Math.min(textarea.scrollHeight, 148) + "px";
		};
		textarea.addEventListener("input", () => {
			sync();
			requestAnimationFrame(syncComposeUi);
		});
		sync();
	}
	function syncComposeUi() {
		autosizeComposer();
		const textarea = document.getElementById("chat_draft");
		const button = document.getElementById(
			composeState.buttonId || "chat_compose_action",
		);
		if (!button) return;
		if (button.dataset.stopBound !== "1") {
			button.dataset.stopBound = "1";
			button.addEventListener(
				"click",
				(event) => {
					if (button.dataset.generating !== "1" || !window.Shiny) return;
					event.preventDefault();
					event.stopPropagation();
					window.Shiny.setInputValue("chat_stop", Date.now(), {
						priority: "event",
					});
				},
				true,
			);
		}
		if (textarea) textarea.readOnly = !composeState.writable;
		const ready = composeState.writable && composeState.connected;
		const uploads = document.querySelector(
			'#chat_attachments input[type="file"]',
		);
		const hasDraft = !!(textarea?.value.trim() || uploads?.files?.length);
		const waiting = !!composeState.waiting;
		const generating = !!composeState.generating;
		button.disabled = waiting
			? true
			: generating
				? !composeState.connected
				: !(ready && hasDraft);
		button.dataset.waiting = waiting ? "1" : "0";
		button.dataset.generating = generating ? "1" : "0";
		button.className = waiting
			? "bslib-submit-textarea-btn btn btn-secondary nb-send-btn is-waiting"
			: generating
				? "bslib-submit-textarea-btn btn btn-outline-warning nb-send-btn is-stop"
				: "bslib-submit-textarea-btn btn btn-primary nb-send-btn is-send";
		button.title = waiting ? "Preparing..." : generating ? "Stop" : "Send";
		button.setAttribute(
			"aria-label",
			waiting ? "Preparing..." : generating ? "Stop" : "Send",
		);
		const iconClass = waiting
			? "bi-hourglass-split"
			: generating
				? "bi-stop-circle"
				: "bi-send";
		if (!button.firstElementChild?.classList.contains(iconClass)) {
			const icon = document.createElement("i");
			icon.className = `bi ${iconClass}`;
			button.replaceChildren(icon);
		}
	}
	window.nbChatSyncComposeUi = syncComposeUi;
	function copyText(text) {
		if (!text || !navigator.clipboard) return;
		navigator.clipboard.writeText(text);
	}
	function bindSkillPanel() {
		if (document.body.dataset.skillsBound === "1") return;
		document.body.dataset.skillsBound = "1";
		const syncSkillsOpen = () => {
			const workspace = document.querySelector(".chat-workspace");
			if (!workspace) return;
			workspace.classList.toggle(
				"skills-open",
				!!document.querySelector(".skills-panel.active") ||
					!!document.querySelector(".token-panel.active"),
			);
		};
		const tooltip = document.createElement("div");
		tooltip.className = "skill-tooltip";
		document.body.appendChild(tooltip);
		const moveTooltip = (event) => {
			const x = Math.min(event.clientX + 14, window.innerWidth - 340);
			const y = Math.min(event.clientY + 14, window.innerHeight - 120);
			tooltip.style.left = Math.max(8, x) + "px";
			tooltip.style.top = Math.max(8, y) + "px";
		};
		const showTooltip = (target, event) => {
			const text = target.getAttribute("data-skill-tooltip") || "";
			if (!text) return;
			tooltip.textContent = text;
			tooltip.classList.add("active");
			moveTooltip(event);
		};
		const hideTooltip = () => {
			tooltip.classList.remove("active");
		};
		document.addEventListener("click", (event) => {
			const copyMessage = event.target.closest("[data-chat-copy]");
			if (copyMessage) {
				copyText(copyMessage.getAttribute("data-chat-copy") || "");
				return;
			}
			const copyOne = event.target.closest("[data-skill-copy]");
			if (copyOne) {
				copyText(copyOne.getAttribute("data-skill-copy") || "");
				return;
			}
			const copySelected = event.target.closest("[data-skill-copy-selected]");
			if (copySelected) {
				const checks = Array.from(
					document.querySelectorAll(".skill-check:checked"),
				);
				copyText(
					checks
						.map((item) => item.getAttribute("data-skill-ref") || "")
						.filter(Boolean)
						.join("\n"),
				);
				return;
			}
		});
		document.addEventListener("mouseover", (event) => {
			const target = event.target.closest("[data-skill-tooltip]");
			if (target) showTooltip(target, event);
		});
		document.addEventListener("mousemove", (event) => {
			if (tooltip.classList.contains("active")) moveTooltip(event);
		});
		document.addEventListener("mouseout", (event) => {
			if (event.target.closest("[data-skill-tooltip]")) hideTooltip();
		});
		new MutationObserver(syncSkillsOpen).observe(document.body, {
			childList: true,
			subtree: true,
			attributes: true,
			attributeFilter: ["class"],
		});
		syncSkillsOpen();
	}
	function hydrateThreadGraph(model, drawflow) {
		if (window.ThreadFlowDrawflow)
			window.ThreadFlowDrawflow.hydrate(model || {}, drawflow || null);
	}
	function resetThreadGraphView() {
		if (window.ThreadFlowDrawflow) window.ThreadFlowDrawflow.resetView();
	}
	function startGraphTimer() {}
	function register() {
		if (registered) return;
		autosizeComposer();
		bindSkillPanel();
		setInterval(refreshProcessTimers, 1000);
		if (
			!window.Shiny ||
			typeof window.Shiny.addCustomMessageHandler !== "function"
		) {
			setTimeout(register, 60);
			return;
		}
		registered = true;
		window.Shiny.addCustomMessageHandler("nb_chat_renderer", (msg) => {
			autosizeComposer();
			const host = getHost(msg.host_id);
			const placeholder = getPlaceholder(msg.placeholder_id);
			if (!host) return;
			if (msg.op === "switch") {
				switchThread(placeholder, msg.sid || "", msg.placeholder_text || "");
				return;
			}
			if (!msg.sid) return;
			const state = ensureThread(msg.sid, host);
			if (msg.op === "hydrate") {
				state.el.replaceChildren(...Array.from(parseHtml(msg.html).childNodes));
				state.streamEl = null;
				if (state.el.classList.contains("is-active") || state.followBottom)
					scrollToBottom(state.el);
				return;
			}
			if (msg.op === "append") {
				appendHtml(state, msg.html || "");
				return;
			}
			if (msg.op === "token") {
				patchToken(state, msg.token || "", msg.turn_id || "");
				return;
			}
			if (msg.op === "finalize") {
				finalizeMessage(state, msg.html || "");
				return;
			}
			if (msg.op === "remove") {
				removeThread(msg.sid, placeholder);
			}
		});
		window.Shiny.addCustomMessageHandler("nb_chat_startup_wait", (msg) => {
			const host = getHost(msg.host_id);
			setStartupWait(host, msg.text || "", !!msg.visible);
		});
		window.Shiny.addCustomMessageHandler("nb_chat_compose", (msg) => {
			composeState.generating = !!msg.generating;
			composeState.connected = !!msg.connected;
			composeState.writable = !!msg.writable;
			composeState.waiting = !!msg.waiting;
			composeState.draft = !!msg.draft;
			composeState.hasThread = !!msg.has_thread;
			composeState.buttonId = msg.button_id || composeState.buttonId;
			syncComposeUi();
		});
		window.Shiny.addCustomMessageHandler("nb_submit_waiting_draft", (msg) => {
			const button = document.getElementById(
				msg.button_id || composeState.buttonId || "chat_compose_action",
			);
			if (!button) return;
			composeState.draft = false;
			composeState.waiting = false;
			syncComposeUi();
			button.click();
		});
		window.Shiny.addCustomMessageHandler("nb_thread_graph", (msg) => {
			if (msg.op === "hydrate") {
				hydrateThreadGraph(msg.model || {}, msg.drawflow || null);
				return;
			}
			if (msg.op === "reset_view") {
				resetThreadGraphView();
			}
		});
		syncComposeUi();
		startGraphTimer();
	}
	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", register, { once: true });
	} else {
		register();
	}
})();
