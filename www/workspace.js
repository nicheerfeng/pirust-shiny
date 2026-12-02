(() => {
	const field = () => document.getElementById("chat_draft");
	const panel = () => document.getElementById("workbench-completions");
	const prefix = "pirust-draft:";
	let key = "";
	let sequence = 0;
	let current = null;
	let pending = null;
	let timer;
	let writing = false;

	function save(draftKey, text) {
		if (!draftKey) return;
		try {
			if (text) localStorage.setItem(prefix + draftKey, text);
			else localStorage.removeItem(prefix + draftKey);
		} catch {
			/* Storage can be disabled. */
		}
	}
	function restore(draftKey) {
		try {
			return localStorage.getItem(prefix + draftKey) || "";
		} catch {
			return "";
		}
	}
	function setText(text, caret = text.length) {
		const input = field();
		if (!input) return;
		input.value = text;
		input.setSelectionRange(caret, caret);
		writing = true;
		input.dispatchEvent(new Event("input", { bubbles: true }));
		writing = false;
		save(key, text);
	}
	function close() {
		clearTimeout(timer);
		current = null;
		panel()?.setAttribute("hidden", "");
	}
	function insert(text, replace = false) {
		const input = field();
		if (!input) return;
		const start = replace ? 0 : input.selectionStart;
		const end = replace ? input.value.length : input.selectionEnd;
		setText(
			input.value.slice(0, start) + text + input.value.slice(end),
			start + text.length,
		);
		input.focus();
		close();
	}
	function submit() {
		const input = field();
		const text = input?.value || "";
		const uploads = document.querySelector(
			'#chat_attachments input[type="file"]',
		);
		if (!text.trim() && !uploads?.files?.length) return;
		close();
		const id = ++sequence;
		if (
			pending &&
			pending.key === key &&
			pending.text === text &&
			Date.now() - pending.sentAt < 1000
		)
			return;
		pending = { id, key, text, sentAt: Date.now() };
		window.Shiny.setInputValue(
			"chat_submit",
			{ text, sequence: id },
			{ priority: "event" },
		);
	}
	window.nbSubmitDraft = submit;

	let quoteTimer;

	function removeQuoteButton() {
		document.querySelector(".quote-pop")?.remove();
	}

	function showQuoteButton() {
		const selection = window.getSelection();
		const text = selection?.toString().trim() || "";
		const node = selection?.anchorNode?.parentElement;
		if (!text || text.length > 4000 || !node?.closest(".nb-msg-body")) {
			removeQuoteButton();
			return;
		}
		const rect = selection.getRangeAt(0).getBoundingClientRect();
		let button = document.querySelector(".quote-pop");
		if (!button) {
			button = document.createElement("button");
			button.type = "button";
			button.className = "quote-pop";
			button.textContent = "引用到输入框";
			button.addEventListener("mousedown", (event) => event.preventDefault());
			button.addEventListener("click", () => {
				const quote = window.getSelection()?.toString().trim();
				if (quote) {
					const newline = String.fromCharCode(10);
					const quoted = quote
						.split(newline)
						.map((line) => `> ${line}`)
						.join(newline);
					insert(newline + quoted + newline + newline);
				}

				removeQuoteButton();
			});
			document.body.append(button);
		}
		button.style.left = `${Math.min(rect.left, window.innerWidth - 170)}px`;
		button.style.top = `${Math.max(8, rect.top - 38)}px`;
	}

	function bind() {
		if (!window.Shiny?.addCustomMessageHandler) {
			document.addEventListener("shiny:connected", bind, { once: true });
			return;
		}
		const shiny = window.Shiny;
		let language = "zh-Hans";
		function translateLabels() {
			const key =
				language === "en"
					? "languageEn"
					: language === "zh-Hant"
						? "languageHant"
						: "languageHans";
			for (const label of document.querySelectorAll("[data-language-hans]")) {
				label.textContent = label.dataset[key];
			}
		}
		if (window.jQuery) {
			window
				.jQuery(document)
				.on("shiny:value", () => requestAnimationFrame(translateLabels));
		}
		shiny.addCustomMessageHandler("workspace_appearance", (message) => {
			language = message.language || "zh-Hans";
			document.documentElement.lang = language;
			translateLabels();
			document.documentElement.dataset.workspaceDensity = message.density;
			document.documentElement.dataset.workspaceFont = message.font;
		});
		shiny.addCustomMessageHandler("workbench_draft", (message) => {
			if (key !== message.key) {
				save(key, field()?.value || "");
				key = message.key;
				setText(restore(key));
				close();
			}
			const status = document.getElementById("workbench-queue");
			if (status)
				status.textContent = message.queued ? `排队 ${message.queued} 条` : "";
		});
		shiny.addCustomMessageHandler("workbench_submitted", (message) => {
			if (message.sequence !== pending?.id) return;
			if (key === pending.key && field()?.value === pending.text) setText("");
			if (key !== pending.key && restore(pending.key) === pending.text)
				save(pending.key, "");
			pending = null;
		});
		shiny.addCustomMessageHandler("workbench_insert", (message) =>
			insert(message.text, message.replace),
		);
		shiny.addCustomMessageHandler("workbench_jump", (message) => {
			requestAnimationFrame(() =>
				requestAnimationFrame(() => {
					const node = Array.from(
						document.querySelectorAll(".is-active [data-entry-id]"),
					).find((item) => item.dataset.entryId === message.entry);
					node?.scrollIntoView({ block: "center" });
					if (node) {
						node.classList.add("workspace-hit-highlight");
						setTimeout(
							() => node.classList.remove("workspace-hit-highlight"),
							1800,
						);
					}
				}),
			);
		});
		shiny.addCustomMessageHandler("workbench_completions", (message) => {
			const host = panel();
			if (!host || current?.id !== message.sequence) return;
			host.replaceChildren();
			for (const item of message.items || []) {
				const button = document.createElement("button");
				button.type = "button";
				button.textContent = item.label;
				button.addEventListener("mousedown", (event) => event.preventDefault());
				button.addEventListener("click", () => {
					const input = field();
					if (!input || !current) return;
					input.setSelectionRange(current.start, current.end);
					insert(item.value + (item.value.endsWith("/") ? "" : " "));
				});
				host.append(button);
			}
			host.hidden = !host.childElementCount;
		});
		document.addEventListener("input", (event) => {
			const input = field();
			if (event.target !== input || writing || !input) return;
			save(key, input.value);
			close();
			const end = input.selectionStart;
			const match = input.value.slice(0, end).match(/(?:^|\s)([@/#][^\s]*)$/u);
			if (!match) return;
			const token = match[1];
			current = { id: ++sequence, start: end - token.length, end };
			const id = current.id;
			timer = setTimeout(
				() =>
					shiny.setInputValue(
						"completion_query",
						{ token, sequence: id },
						{ priority: "event" },
					),
				180,
			);
		});
		document.addEventListener("change", (event) => {
			if (event.target.closest?.("#chat_attachments"))
				window.nbChatSyncComposeUi?.();
		});
		document.addEventListener(
			"keydown",
			(event) => {
				if (event.isComposing || event.keyCode === 229) return;
				if (event.target?.id === "picker_path" && event.key === "Enter") {
					event.preventDefault();
					shiny.setInputValue("picker_go", Date.now(), { priority: "event" });
				}
				if (event.target !== field()) return;
				if (event.key === "Escape") close();
				if (!panel()?.hidden && event.key === "Tab") {
					const first = panel()?.querySelector("button");
					if (first) {
						event.preventDefault();
						first.click();
					}
				}
			},
			true,
		);
		document.addEventListener("click", (event) => {
			const file = event.target.closest?.("[data-workspace-file]");
			if (file)
				shiny.setInputValue("workspace_written", file.dataset.workspaceFile, {
					priority: "event",
				});
			if (!event.target.closest?.("#workbench-completions, #chat_draft"))
				close();
		});
		let dragged = null;
		document.addEventListener("dragstart", (event) => {
			const project = event.target.closest?.("[data-project-path]");
			if (!project || !event.dataTransfer) return;
			dragged = project.dataset.projectPath;
			event.dataTransfer.setData(
				"text/plain",
				project.querySelector(".folder-name")?.textContent || "Project",
			);
			event.dataTransfer.effectAllowed = "move";
		});
		document.addEventListener("dragover", (event) => {
			const target = event.target.closest?.("[data-project-path]");
			if (dragged && target && target.dataset.projectPath !== dragged)
				event.preventDefault();
		});
		document.addEventListener("drop", (event) => {
			const target = event.target.closest?.("[data-project-path]");
			if (!dragged || !target) return;
			event.preventDefault();
			shiny.setInputValue(
				"project_reorder",
				{ source: dragged, before: target.dataset.projectPath },
				{ priority: "event" },
			);
			dragged = null;
		});
		document.addEventListener("dragend", () => {
			dragged = null;
		});
		// 设置面板：编辑反馈先本地生效，滚动位置在重绘后还原
		let paneScroll = 0;
		document.addEventListener(
			"scroll",
			(event) => {
				const pane = event.target;
				if (pane instanceof Element && pane.classList.contains("settings-pane"))
					paneScroll = pane.scrollTop;
			},
			true,
		);
		document.addEventListener(
			"click",
			(event) => {
				const edit = event.target.closest?.(".provider-actions .wbtn-icon[title='编辑']");
				if (edit) {
					edit.closest(".provider-card")?.classList.add("is-editing");
					return;
				}
				const cancel = event.target.closest?.(".provider-form-actions .wbtn-ghost");
				if (cancel) cancel.closest(".provider-card")?.classList.remove("is-editing");
			},
			true,
		);
		if (window.jQuery) {
			window
				.jQuery(document)
				.on("shiny:value", (event) => {
					if (event.target?.id !== "settings_panel") return;
					const pane = document.querySelector(".settings-pane");
					if (pane) pane.scrollTop = paneScroll;
				});
		}

		document.addEventListener("selectionchange", () => {
			clearTimeout(quoteTimer);
			quoteTimer = setTimeout(showQuoteButton, 120);
		});
		window.addEventListener("scroll", removeQuoteButton, true);
	}
	bind();
})();
