(() => {
	const threads = new Map();
	let registered = false;
	let movingDepth = 0;
	let restoring = false;
	let restoreSeq = 0;
	let visibilityObs = null;

	function isViewportLocked() {
		return movingDepth > 0 || restoring;
	}

	function activeThread() {
		return [...threads.values()].find((item) => item.el.classList.contains("is-active")) || null;
	}

	// 严格判断线程视口是否对用户真实可见：排除隐藏浮窗、visibility:hidden 的后台页与 detach 态。
	function isThreadVisuallyReadable(el) {
		if (!el || !el.isConnected || !el.classList.contains("is-active") || el.clientHeight <= 0) {
			return false;
		}
		if (el.closest("[hidden]")) {
			return false;
		}
		return getComputedStyle(el).visibility !== "hidden";
	}

	// 仅在线程真实可见且非事务/恢复锁定期间，快照当前 scrollTop 与贴底状态。
	function captureThreadViewport(state) {
		if (!state || isViewportLocked() || !isThreadVisuallyReadable(state.el)) return false;
		state.scrollTop = state.el.scrollTop;
		state.followBottom = isNearBottom(state.el);
		state.hasScrolled = true;
		return true;
	}

	// 按内存状态应用目标视口：未滚动过或原本贴底则落底，否则精确还原 scrollTop（含真实顶部 0）。
	function applyThreadViewport(state) {
		if (!state || !isThreadVisuallyReadable(state.el)) return false;
		if (!state.hasScrolled || state.followBottom) {
			state.el.scrollTop = state.el.scrollHeight;
		} else {
			const maxTop = Math.max(0, state.el.scrollHeight - state.el.clientHeight);
			state.el.scrollTop = Math.max(0, Math.min(state.scrollTop, maxTop));
		}
		refreshJumpButton(state);
		return true;
	}

	// 在容器真正可见时按双帧稳定布局恢复阅读视口；不可见时不写入内存、直接退出。
	function restoreViewport() {
		const seq = ++restoreSeq;
		const active = activeThread();
		if (!active || !isThreadVisuallyReadable(active.el)) {
			restoring = false;
			return;
		}
		restoring = true;
		const run = (frame) => {
			if (seq !== restoreSeq) return;
			const cur = activeThread();
			if (!cur || !isThreadVisuallyReadable(cur.el)) {
				restoring = false;
				return;
			}
			applyThreadViewport(cur);
			if (frame < 1) {
				requestAnimationFrame(() => run(frame + 1));
			} else {
				restoring = false;
			}
		};
		requestAnimationFrame(() => run(0));
	}

	// 无定时器原子搬家事务：先快照（仅可见时）-> 执行 DOM 搬家/切页 -> 仅在目标可见时双帧恢复。
	function preserveViewport(fn) {
		if (movingDepth === 0) {
			captureThreadViewport(activeThread());
		}
		movingDepth += 1;
		try {
			return fn();
		} finally {
			movingDepth = Math.max(0, movingDepth - 1);
			if (movingDepth === 0) {
				restoreViewport();
			}
		}
	}

	// 兼容旧接口名，统一收敛到同一真实可见性判断与恢复事务。
	function saveScrollState() {
		captureThreadViewport(activeThread());
	}
	function restoreScrollState() {
		restoreViewport();
	}

	// 监听浮窗与 AI 主页面的 hidden 切换：任何入口使其重新可见时自动还原视口。
	function bindViewportVisibilityObserver() {
		if (visibilityObs || typeof MutationObserver !== "function") return;
		const targets = [
			document.getElementById("ai_float_overlay"),
			document.querySelector('.life-page[data-page="ai_agent"]'),
		].filter(Boolean);
		if (!targets.length) return;
		visibilityObs = new MutationObserver(() => {
			if (movingDepth > 0) return;
			const cur = activeThread();
			if (cur && isThreadVisuallyReadable(cur.el)) {
				restoreViewport();
			}
		});
		targets.forEach((node) => {
			visibilityObs.observe(node, { attributes: true, attributeFilter: ["hidden"] });
		});
	}
	const COMPOSE_ICONS = {
		"hourglass-split":
			'<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M2.5 15a.5.5 0 1 1 0-1h1v-1a4.5 4.5 0 0 1 2.557-4.06c.29-.139.443-.377.443-.59v-.7c0-.213-.154-.451-.443-.59A4.5 4.5 0 0 1 3.5 3V2h-1a.5.5 0 0 1 0-1h11a.5.5 0 0 1 0 1h-1v1a4.5 4.5 0 0 1-2.557 4.06c-.29.139-.443.377-.443.59v.7c0 .213.154.451.443.59A4.5 4.5 0 0 1 12.5 13v1h1a.5.5 0 0 1 0 1zm2-13v1c0 .537.12 1.045.337 1.5h6.326c.216-.455.337-.963.337-1.5V2zm3 6.35c0 .701-.478 1.236-1.011 1.492A3.5 3.5 0 0 0 4.5 13s.866-1.299 3-1.48zm1 0v3.17c2.134.181 3 1.48 3 1.48a3.5 3.5 0 0 0-1.989-3.158C8.978 9.586 8.5 9.052 8.5 8.351z"/></svg>',
		"stop-circle":
			'<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 15A7 7 0 1 1 8 1a7 7 0 0 1 0 14m0 1A8 8 0 1 0 8 0a8 8 0 0 0 0 16"/><path d="M5 6.5A1.5 1.5 0 0 1 6.5 5h3A1.5 1.5 0 0 1 11 6.5v3A1.5 1.5 0 0 1 9.5 11h-3A1.5 1.5 0 0 1 5 9.5z"/></svg>',
		send:
			'<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M15.854.146a.5.5 0 0 1 .11.54l-5.819 14.547a.75.75 0 0 1-1.329.124l-3.178-4.995L.643 7.184a.75.75 0 0 1 .124-1.33L15.314.037a.5.5 0 0 1 .54.11ZM6.636 10.07l2.761 4.338L14.13 2.576zm6.787-8.201L1.591 6.602l4.339 2.76z"/></svg>',
	};
	const composeState = {
		generating: false,
		connected: true,
		writable: true,
		waiting: false,
		draft: false,
		hasThread: false,
		buttonId: "pr_chat_compose_action",
	};

	function rootNode() {
		return document.querySelector(".pr-root");
	}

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
		const button = jumpButton(
			state.el.closest(".nb-chat-stage")?.querySelector(".nb-chat-host"),
		);
		if (!button) return;
		const behind =
			state.el.scrollHeight - state.el.scrollTop - state.el.clientHeight > 120;
		button.classList.toggle(
			"is-visible",
			active && behind && !state.followBottom,
		);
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
		if (total < 1) return "";
		const minutes = Math.floor(total / 60);
		const rest = total % 60;
		return minutes
			? rest ? minutes + "分" + rest + "秒" : minutes + "分"
			: total + "秒";
	}
	function refreshProcessTimers() {
		document
			.querySelectorAll(".pr-root .nb-turn-process.is-live[data-started-at]")
			.forEach((box) => {
				const startedAt = Number(box.getAttribute("data-started-at") || "");
				const meta = box.querySelector("[data-pr-timer-elapsed]");
				if (!meta || !Number.isFinite(startedAt)) return;
				const steps = Number(box.getAttribute("data-step-count") || "0");
				const tools = Number(box.getAttribute("data-tool-count") || "0");
				const parts = [];
				if (steps > 0) parts.push(steps + " 个步骤");
				if (tools > 0) parts.push(tools + " 次工具调用");
				const elapsed = formatElapsed(Date.now() / 1000 - startedAt);
				if (elapsed) parts.push("用时 " + elapsed);
				meta.textContent = parts.join(" · ");
			});
	}
	function captureDetailsState(container) {
		const turnOpen = new Set();
		const stepOpen = new Set();
		if (!container) return { turnOpen, stepOpen };
		container.querySelectorAll(".nb-turn-disclosure[open]").forEach((el) => {
			const turn = el.closest(".nb-turn-process[data-turn-id]");
			const tid = turn ? turn.getAttribute("data-turn-id") : "";
			if (tid) turnOpen.add(tid);
		});
		container.querySelectorAll("details[data-step-id][open]").forEach((el) => {
			const sid = el.getAttribute("data-step-id");
			if (sid) stepOpen.add(sid);
		});
		return { turnOpen, stepOpen };
	}
	function restoreDetailsState(container, snapshot) {
		if (!container || !snapshot) return;
		container.querySelectorAll(".nb-turn-disclosure").forEach((el) => {
			const turn = el.closest(".nb-turn-process[data-turn-id]");
			const tid = turn ? turn.getAttribute("data-turn-id") : "";
			if (tid && snapshot.turnOpen.has(tid)) el.open = true;
		});
		container.querySelectorAll("details[data-step-id]").forEach((el) => {
			const sid = el.getAttribute("data-step-id");
			if (sid && snapshot.stepOpen.has(sid)) el.open = true;
		});
	}
	function scrollTickerWindows(root) {
		if (!root) return;
		requestAnimationFrame(() => {
			root.querySelectorAll(".nb-ticker-window").forEach((win) => {
				win.scrollTop = win.scrollHeight;
			});
		});
	}
	function getHost(id) {
		return document.getElementById(id || "pr_chat_renderer_host");
	}
	function getPlaceholder(id) {
		return document.getElementById(id || "pr_chat_renderer_placeholder");
	}
	function ensureThread(sid, host) {
		let state = threads.get(sid);
		if (state && state.el.isConnected) return state;
		const el = document.createElement("section");
		el.className = "nb-thread";
		el.dataset.sid = sid;
		host.appendChild(el);
		state = { el: el, scrollTop: 0, hasScrolled: false, followBottom: true, streamEl: null };
		// 仅在容器真实可见且非事务/恢复锁定期间记录阅读视口，避免 detach 归零污染内存记忆。
		el.addEventListener(
			"scroll",
			() => {
				if (isViewportLocked() || !isThreadVisuallyReadable(el)) return;
				state.scrollTop = el.scrollTop;
				state.hasScrolled = true;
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
		captureThreadViewport(state);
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
		scrollTickerWindows(state.el);
		restoreViewport();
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
	function stripLeadingThink(raw) {
		const text = String(raw || "");
		const closed = text.match(/^\s*<(think|thinking)>\s*[\s\S]*?<\/\1>\s*/i);
		if (closed) return text.slice(closed[0].length);
		if (/^\s*<(think|thinking)>\b/i.test(text)) return "";
		return text;
	}
	function renderStreamBody(body, raw, allowHtmlPreview = true) {
		if (!body) return;
		const clean = allowHtmlPreview ? stripLeadingThink(raw) : String(raw || "");
		if (allowHtmlPreview && looksLikeHtmlPreview(clean)) {
			body.classList.add("nb-raw-html-stream");
			body.textContent = clean || "";
			return;
		}
		body.classList.remove("nb-raw-html-stream");
		if (typeof marked !== "undefined") {
			body.replaceChildren(...markdownContent(clean));
			return;
		}
		body.textContent = clean || "";
	}
	function hydratePendingMarkdown(root) {
		if (!root) return;
		root.querySelectorAll('.nb-md-body[data-md-pending="1"]').forEach((el) => {
			const raw = el.textContent || "";
			el.removeAttribute("data-md-pending");
			renderStreamBody(el, raw, false);
		});
	}
	function appendHtml(state, html) {
		const active = state.el.classList.contains("is-active");
		const keepBottom = active && isNearBottom(state.el);
		if (state.streamEl && state.streamEl.isConnected) state.streamEl.remove();
		const box = parseHtml(html);
		hydratePendingMarkdown(box);
		if (box.querySelector(".nb-msg-user")) {
			state.el.querySelectorAll("[data-chat-rollback]").forEach((btn) => btn.remove());
		}
		while (box.firstChild) state.el.appendChild(box.firstChild);
		state.streamEl = null;
		scrollTickerWindows(state.el);
		if (active && (keepBottom || state.followBottom)) scrollToBottom(state.el);
		refreshJumpButton(state);
	}
	function patchProcess(state, turnId, htmlBlock, clearStream) {
		const active = state.el.classList.contains("is-active");
		const keepBottom = active && isNearBottom(state.el);
		if (clearStream && state.streamEl && state.streamEl.isConnected) {
			state.streamEl.remove();
			state.streamEl = null;
		}
		const sel = turnId
			? '.nb-turn[data-turn-id="' + CSS.escape(String(turnId)) + '"]'
			: "";
		let turnSection = sel ? state.el.querySelector(sel) : null;
		if (!turnSection && turnId) {
			turnSection = document.createElement("section");
			turnSection.className = "nb-turn";
			turnSection.dataset.turnId = String(turnId);
			state.el.appendChild(turnSection);
		}
		if (!turnSection) return;
		const existing = turnSection.querySelector(".nb-turn-process");
		const snapshot = captureDetailsState(existing || turnSection);
		if (!htmlBlock) {
			if (existing) existing.remove();
			return;
		}
		const box = parseHtml(htmlBlock);
		hydratePendingMarkdown(box);
		const nextProc = box.querySelector(".nb-turn-process") || box.firstElementChild;
		if (!nextProc) return;
		restoreDetailsState(nextProc, snapshot);
		if (existing) {
			existing.replaceWith(nextProc);
		} else {
			const msg = turnSection.querySelector(".nb-msg-assistant");
			if (msg) turnSection.insertBefore(nextProc, msg);
			else turnSection.appendChild(nextProc);
		}
		scrollTickerWindows(nextProc);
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
				const turnBox = turnId
					? state.el.querySelector(
							'.nb-turn[data-turn-id="' + CSS.escape(String(turnId)) + '"]',
						)
					: null;
				(turnBox || state.el).appendChild(msg);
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
					renderStreamBody(body, raw, true);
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
			hydratePendingMarkdown(box);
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
				renderStreamBody(body, current.dataset.rawText, true);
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
		const textarea = document.getElementById("pr_chat_draft");
		if (!textarea || textarea.dataset.bound === "1") return;
		textarea.dataset.bound = "1";
		const sync = () => {
			textarea.style.height = "0px";
			textarea.style.height = Math.min(textarea.scrollHeight, 148) + "px";
			window.PiRustAgent?.syncComposerHighlight?.();
		};
		const refreshUi = () => {
			sync();
			requestAnimationFrame(syncComposeUi);
		};
		textarea.addEventListener("input", refreshUi);
		textarea.addEventListener("compositionupdate", refreshUi);
		textarea.addEventListener("compositionend", refreshUi);
		textarea.addEventListener("change", refreshUi);
		sync();
	}
	function syncComposeUi() {
		autosizeComposer();
		const textarea = document.getElementById("pr_chat_draft");
		const button = document.getElementById(
			composeState.buttonId || "pr_chat_compose_action",
		);
		if (!button) return;
		// 解绑 bslib 默认 submit-textarea 的清框点击与无保护 Enter，避免在 submitDraft 前吞掉手机端输入。
		if (window.jQuery) {
			if (textarea) window.jQuery(textarea).off(".textSubmitInputBinding");
			window.jQuery(button).off(".textSubmitInputBinding");
		}
		if (button.dataset.stopBound !== "1") {
			button.dataset.stopBound = "1";
			button.addEventListener(
				"click",
				(event) => {
					if (button.dataset.generating !== "1" || !window.Shiny) return;
					event.preventDefault();
					event.stopPropagation();
					window.Shiny.setInputValue("pr_chat_stop", Date.now(), {
						priority: "event",
					});
				},
				true,
			);
		}
		if (textarea) textarea.readOnly = !composeState.writable;
		const ready = composeState.writable && composeState.connected;
		const uploads = document.querySelector(
			'#pr_chat_attachments[type="file"], #pr_chat_attachments input[type="file"]',
		);
		const hasPreviewChips =
			document.querySelectorAll(
				".pr-root .nb-composer-img-item, .pr-root .attachment-chip",
			).length > 0;
		const hasDraft = !!(
			textarea?.value.trim() ||
			uploads?.files?.length ||
			hasPreviewChips
		);
		const waiting = !!composeState.waiting;
		const generating = !!composeState.generating;
		const isDisabled = waiting
			? true
			: generating
				? !composeState.connected
				: !(ready && hasDraft);
		button.disabled = isDisabled;
		button.setAttribute("aria-disabled", String(isDisabled));
		if (isDisabled) button.setAttribute("tabindex", "-1");
		else button.removeAttribute("tabindex");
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
		const iconName = waiting
			? "hourglass-split"
			: generating
				? "stop-circle"
				: "send";
		if (button.firstElementChild?.getAttribute("data-pr-icon") !== iconName) {
			const icon = document.createElement("i");
			icon.className = "pr-ic";
			icon.setAttribute("data-pr-icon", iconName);
			icon.innerHTML = COMPOSE_ICONS[iconName] || "";
			button.replaceChildren(icon);
		}
	}
	window.PiRustAgent = {
		...(window.PiRustAgent || {}),
		syncComposeUi,
		preserveViewport,
		saveScrollState,
		restoreScrollState,
	};

	function bindSkillPanel() {
		if (document.body.dataset.prSkillsBound === "1") return;
		document.body.dataset.prSkillsBound = "1";
		const syncSkillsOpen = () => {
			const workspace = document.querySelector(".pr-root .chat-workspace");
			if (!workspace) return;
			workspace.classList.toggle(
				"skills-open",
				!!document.querySelector(".pr-root .skills-panel.active") ||
					!!document.querySelector(".pr-root .token-panel.active"),
			);
		};
		const observerTarget = rootNode() || document.body;
		new MutationObserver(syncSkillsOpen).observe(observerTarget, {
			childList: true,
			subtree: true,
			attributes: true,
			attributeFilter: ["class"],
		});
		if (window.jQuery) {
			window.jQuery(document).on("shiny:value", (event) => {
				if (event.target?.id === "pr_skills_panel") {
					requestAnimationFrame(syncSkillsOpen);
				}
			});
		}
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
		bindViewportVisibilityObserver();
		if (!window.__prProcessTimer) {
			window.__prProcessTimer = setInterval(refreshProcessTimers, 1000);
		}
		if (
			!window.Shiny ||
			typeof window.Shiny.addCustomMessageHandler !== "function"
		) {
			setTimeout(register, 60);
			return;
		}
		registered = true;
		if (!window.__prTimelineClicksBound) {
			window.__prTimelineClicksBound = true;
			document.addEventListener("click", (event) => {
				const expandBtn = event.target.closest?.(".pr-root [data-ticker-expand]");
				if (expandBtn) {
					const proc = expandBtn.closest(".nb-turn-process");
					const disclosure = proc ? proc.querySelector(".nb-turn-disclosure") : null;
					if (disclosure) disclosure.open = true;
					return;
				}
				const fileLinkInSummary = event.target.closest?.(
					".pr-root summary [data-workspace-file]",
				);
				if (fileLinkInSummary) {
					event.preventDefault();
				}
			});
		}
		window.Shiny.addCustomMessageHandler("pr_chat_renderer", (msg) => {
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
				const shouldFollow = !state.hasScrolled || state.followBottom;
				const snapshot = captureDetailsState(state.el);
				const box = parseHtml(msg.html);
				hydratePendingMarkdown(box);
				restoreDetailsState(box, snapshot);
				state.el.replaceChildren(...Array.from(box.childNodes));
				state.streamEl = null;
				scrollTickerWindows(state.el);
				if (state.el.classList.contains("is-active")) {
					if (shouldFollow) {
						state.followBottom = true;
						scrollToBottom(state.el);
					} else {
						restoreViewport();
					}
				}
				return;
			}
			if (msg.op === "process_patch") {
				patchProcess(
					state,
					msg.turn_id || "",
					msg.html || "",
					!!msg.clear_stream,
				);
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
		window.Shiny.addCustomMessageHandler("pr_chat_startup_wait", (msg) => {
			const host = getHost(msg.host_id);
			setStartupWait(host, msg.text || "", !!msg.visible);
		});
		window.Shiny.addCustomMessageHandler("pr_chat_compose", (msg) => {
			composeState.generating = !!msg.generating;
			composeState.connected = !!msg.connected;
			composeState.writable = !!msg.writable;
			composeState.waiting = !!msg.waiting;
			composeState.draft = !!msg.draft;
			composeState.hasThread = !!msg.has_thread;
			composeState.buttonId = msg.button_id || composeState.buttonId;
			syncComposeUi();
		});
		window.Shiny.addCustomMessageHandler("pr_submit_waiting_draft", (msg) => {
			const button = document.getElementById(
				msg.button_id || composeState.buttonId || "pr_chat_compose_action",
			);
			if (!button) return;
			composeState.draft = false;
			composeState.waiting = false;
			syncComposeUi();
			button.click();
		});
		window.Shiny.addCustomMessageHandler("pr_thread_graph", (msg) => {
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
