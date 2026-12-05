(() => {
	const field = () => document.getElementById("pr_chat_draft");
	const panel = () => document.getElementById("pr-workbench-completions");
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
			'#pr_chat_attachments input[type="file"]',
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
		window.Shiny?.setInputValue(
			"pr_chat_submit",
			{ text, sequence: id },
			{ priority: "event" },
		);
	}
	window.PiRustAgent = { ...(window.PiRustAgent || {}), submitDraft: submit };

	let quoteTimer;

	function removeQuoteButton() {
		document.querySelector(".pr-quote-pop")?.remove();
	}

	function showQuoteButton() {
		const selection = window.getSelection();
		const text = selection?.toString().trim() || "";
		const node = selection?.anchorNode?.parentElement;
		if (!text || text.length > 4000 || !node?.closest(".pr-root .nb-msg-body")) {
			removeQuoteButton();
			return;
		}
		const rect = selection.getRangeAt(0).getBoundingClientRect();
		let button = document.querySelector(".pr-quote-pop");
		if (!button) {
			button = document.createElement("button");
			button.type = "button";
			button.className = "pr-quote-pop";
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

	// 服务商胶囊切换 + 公共卡/模型卡 JSON 直编（每排 3 卡、底部横向可滚）。
	function bindSettings(shiny) {
		const MODEL_TEMPLATE = JSON.stringify(
			{ id: "", name: "", input: ["text"], reasoning: false, contextWindow: 128000, maxTokens: 8192 },
			null,
			2,
		);
		const activateTab = (root, name) => {
			for (const tab of root.querySelectorAll("[data-pr-tab]")) {
				tab.classList.toggle("is-active", tab.dataset.prTab === name);
			}
			for (const pane of root.querySelectorAll(".provider-pane")) {
				const isTarget = name === "__new__"
					? pane.hasAttribute("data-pr-provider-new")
					: !pane.hasAttribute("data-pr-provider-new") && pane.dataset.prProvider === name;
				pane.hidden = !isTarget;
			}
		};
		const syncModelCount = (pane) => {
			const count = pane.querySelectorAll(".provider-grid-card.is-model").length;
			const label = pane.querySelector("[data-pr-model-count]");
			if (label) label.textContent = `公共配置与模型清单 · ${count} 个模型`;
			const isNew = pane.hasAttribute("data-pr-provider-new");
			for (const delBtn of pane.querySelectorAll('.provider-grid-card.is-model [data-pr-model-op="delete"]')) {
				delBtn.disabled = !isNew && count <= 1;
			}
		};
		const createModelCard = (pane) => {
			const grid = pane.querySelector("[data-pr-cards-grid]");
			const templateCard = grid?.querySelector(".provider-grid-card.is-model");
			if (!grid || !templateCard) return;
			const card = templateCard.cloneNode(true);
			card.dataset.prUnsaved = "1";
			const title = card.querySelector("[data-pr-card-title]");
			const sub = card.querySelector("[data-pr-card-sub]");
			const box = card.querySelector("[data-pr-model-json]");
			if (title) title.textContent = "新模型";
			if (sub) sub.textContent = "填写下方 id";
			if (box) {
				box.value = MODEL_TEMPLATE;
				box.classList.remove("is-invalid");
			}
			grid.append(card);
			syncModelCount(pane);
			card.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "end" });
			box?.focus();
		};
		const parseBox = (box) => {
			try {
				box.classList.remove("is-invalid");
				const parsed = JSON.parse(box.value);
				if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error();
				return parsed;
			} catch {
				box.classList.add("is-invalid");
				box.focus();
				return null;
			}
		};
		const savePane = (pane, message, excludeCard = null) => {
			const isNew = pane.hasAttribute("data-pr-provider-new");
			const name = isNew
				? (pane.querySelector('[data-pr-field="name"]')?.value || "").trim()
				: pane.dataset.prProvider || "";
			if (isNew && !name) {
				pane.querySelector('[data-pr-field="name"]')?.focus();
				return;
			}
			const pubBox = pane.querySelector("[data-pr-public-json]");
			const pubObj = pubBox ? parseBox(pubBox) : null;
			if (!pubObj) return;
			const models = [];
			for (const box of pane.querySelectorAll("[data-pr-model-json]")) {
				if (excludeCard && box.closest(".provider-grid-card") === excludeCard) continue;
				const item = parseBox(box);
				if (!item) return;
				models.push(item);
			}
			const apiKey = pane.querySelector('[data-pr-field="apiKey"]')?.value || "";
			shiny.setInputValue(
				"pr_provider_save",
				{ isNew, name, apiKey, public: pubObj, models, message: message || `已保存服务商「${name}」` },
				{ priority: "event" },
			);
		};

		document.addEventListener("input", (event) => {
			const box = event.target.closest?.(".pr-root [data-pr-model-json]");
			if (!box) return;
			box.classList.remove("is-invalid");
			const card = box.closest(".provider-grid-card");
			try {
				const obj = JSON.parse(box.value);
				if (obj && typeof obj === "object") {
					const title = card?.querySelector("[data-pr-card-title]");
					const sub = card?.querySelector("[data-pr-card-sub]");
					if (title) title.textContent = obj.name || obj.id || "新模型";
					if (sub) sub.textContent = obj.id || "填写下方 id";
				}
			} catch {
				// 编辑过程中的不完整 JSON 保持原标题显示。
			}
		});

		document.addEventListener("click", (event) => {
			const root = event.target.closest?.(".pr-root .provider-list");
			if (!root) return;
			const tab = event.target.closest("[data-pr-tab]");
			if (tab) {
				activateTab(root, tab.dataset.prTab);
				return;
			}
			const provBtn = event.target.closest("[data-pr-provider-op]");
			if (provBtn) {
				const op = provBtn.dataset.prProviderOp;
				const pane = provBtn.closest(".provider-pane");
				if (op === "open-new") {
					const newTab = root.querySelector('[data-pr-tab="__new__"]');
					if (newTab) newTab.hidden = false;
					activateTab(root, "__new__");
					root.querySelector('[data-pr-provider-new] [data-pr-field="name"]')?.focus();
					return;
				}
				if (op === "cancel-new") {
					const newTab = root.querySelector('[data-pr-tab="__new__"]');
					const firstTab = root.querySelector('[data-pr-tab]:not([data-pr-tab="__new__"])');
					if (newTab && firstTab) {
						newTab.hidden = true;
						activateTab(root, firstTab.dataset.prTab);
					}
					return;
				}
				if (op === "toggle-key" && pane) {
					const keyInput = pane.querySelector('[data-pr-field="apiKey"]');
					if (keyInput) {
						const reveal = keyInput.type === "password";
						keyInput.type = reveal ? "text" : "password";
						provBtn.setAttribute("aria-pressed", String(reveal));
					}
					return;
				}
				if (op === "add-model" && pane) {
					createModelCard(pane);
					return;
				}
				if (op === "save" && pane) {
					savePane(pane);
					return;
				}
				if (op === "delete" && pane) {
					if (provBtn.dataset.confirm === "1") {
						shiny.setInputValue(
							"pr_provider_delete",
							{ name: pane.dataset.prProvider || "" },
							{ priority: "event" },
						);
						return;
					}
					if (!provBtn.dataset.origHtml) provBtn.dataset.origHtml = provBtn.innerHTML;
					provBtn.dataset.confirm = "1";
					provBtn.classList.add("is-confirming");
					provBtn.textContent = "确认?";
					setTimeout(() => {
						if (!provBtn.isConnected) return;
						delete provBtn.dataset.confirm;
						provBtn.classList.remove("is-confirming");
						if (provBtn.dataset.origHtml) provBtn.innerHTML = provBtn.dataset.origHtml;
					}, 3000);
					return;
				}
			}
			const modelBtn = event.target.closest("[data-pr-model-op]");
			if (!modelBtn) return;
			const op = modelBtn.dataset.prModelOp;
			const card = modelBtn.closest(".provider-grid-card");
			const pane = modelBtn.closest(".provider-pane");
			if (!card || !pane) return;
			if (op === "copy") {
				const text = card.querySelector("[data-pr-model-json]")?.value || "";
				if (text && navigator.clipboard) navigator.clipboard.writeText(text);
				return;
			}
			if (op === "save") {
				savePane(pane);
				return;
			}
			if (op === "delete") {
				const unsaved = card.dataset.prUnsaved === "1";
				const isNew = pane.hasAttribute("data-pr-provider-new");
				const count = pane.querySelectorAll(".provider-grid-card.is-model").length;
				if (count <= 1) return;
				if (unsaved || isNew) {
					card.remove();
					syncModelCount(pane);
					return;
				}
				savePane(pane, "已删除模型", card);
			}
		});

		if (!window.jQuery) return;
		window.jQuery(document).on("shiny:value", (event) => {
			const host = event.target;
			if (host?.id !== "pr_settings_panel") return;
			const oldPane = host.querySelector(".settings-panel.active .settings-pane");
			const top = oldPane?.scrollTop ?? 0;
			requestAnimationFrame(() => {
				const pane = host.querySelector(".settings-panel.active .settings-pane");
				if (pane) pane.scrollTop = top;
			});
		});
	}

	// 注册 AI 左栏的项目排序、行内确认和搜索交互。
	function bindSidebar(shiny) {
		const gripSelector = "[data-pr-project-grip]";
		const projectSelector = "[data-project-path]";
		const removeSelector = "[data-pr-project-remove]";
		const openConfirmation = ".project-remove-confirm:not([hidden])";
		const projectsIn = (tree) => Array.from(tree.querySelectorAll(projectSelector));
		let drag = null;
		let marker = null;
		let saving = false;

		// 只留一个前/后插入标记，取消时不改动列表。
		function showDrop(group, after = false) {
			const className = after ? "project-insert-after" : "project-insert-before";
			if (group === marker && group?.classList.contains(className)) return;
			marker?.classList.remove("project-insert-before", "project-insert-after");
			marker = group;
			marker?.classList.add(className);
		}

		// 落点取整组项目的上下半区，保留项目与其会话的层级。
		function dropAt(projects, y) {
			for (const group of projects) {
				const bounds = group.getBoundingClientRect();
				if (y <= bounds.bottom) return { group, after: y >= bounds.top + bounds.height / 2 };
			}
			return { group: projects.at(-1), after: true };
		}

		// 允许放在列表留白，越过列表边界则取消落点。
		function inTree(bounds, x, y) {
			return x >= bounds.left && x < bounds.right && y >= bounds.top && y < bounds.bottom;
		}

		// 提交新顺序前跳过原位落点，等待服务端保存而不提前搬动 DOM。
		function saveMove(projects, source, { group, after }) {
			if (saving || source === group || !group) return;
			const order = projects.filter((row) => row !== source);
			order.splice(order.indexOf(group) + Number(after), 0, source);
			if (order.every((row, index) => row === projects[index])) return;
			saving = true;
			shiny.setInputValue(
				"pr_project_reorder",
				{ paths: order.map((row) => row.dataset.projectPath) },
				{ priority: "event" },
			);
		}

		// 接近列表边缘时随指针滚动，滚动后重新计算插入线。
		function updateGuide() {
			if (!drag?.active) return;
			drag.frame = null;
			const { tree, projects, source, x, y } = drag;
			if (!tree.isConnected) { finishDrag(); return; }
			const bounds = tree.getBoundingClientRect();
			if (!inTree(bounds, x, y)) { showDrop(null); return; }
			const edge = Math.min(28, bounds.height / 4);
			const scroll = tree.scrollTop;
			tree.scrollTop += y < bounds.top + edge ? -8 : y >= bounds.bottom - edge ? 8 : 0;
			const { group, after } = dropAt(projects, y);
			showDrop(group === source ? null : group, after);
			if (tree.scrollTop !== scroll) scheduleGuide();
		}

		// 合并高频指针和滚动事件，每帧最多更新一次落点。
		function scheduleGuide() {
			if (drag?.active && drag.frame === null) drag.frame = requestAnimationFrame(updateGuide);
		}

		// 指针释放、取消或列表重绘时清理状态，只有有效释放才保存。
		function finishDrag(event = null, commit = false) {
			if (!drag || (event && drag.pointerId !== event.pointerId)) return;
			const { tree, projects, source, pointerId, active, frame } = drag;
			const drop = commit && active && tree.isConnected &&
				inTree(tree.getBoundingClientRect(), event.clientX, event.clientY)
				? dropAt(projects, event.clientY) : null;
			drag = null;
			if (frame !== null) cancelAnimationFrame(frame);
			showDrop(null);
			source.classList.remove("is-project-pressed", "is-project-dragging");
			tree.classList.remove("is-project-sorting");
			if (tree.hasPointerCapture(pointerId)) tree.releasePointerCapture(pointerId);
			if (drop) saveMove(projects, source, drop);
		}

		// 首次点击只展示确认行，默认把键盘焦点放到取消按钮。
		function setRemoveConfirmation(project, open, restoreFocus = false) {
			const panel = project.querySelector(".project-remove-confirm");
			const trigger = project.querySelector('[data-pr-project-remove="open"]');
			panel.hidden = !open;
			trigger.setAttribute("aria-expanded", String(open));
			if (open) panel.querySelector('[data-pr-project-remove="cancel"]').focus();
			else if (restoreFocus) trigger.focus({ preventScroll: true });
		}

		document.addEventListener("click", (event) => {
			const button = event.target.closest?.(`.pr-root ${removeSelector}`);
			if (!button) return;
			const project = button.closest(projectSelector);
			const panel = project.querySelector(".project-remove-confirm");
			const action = button.dataset.prProjectRemove;
			if (action === "open") {
				const other = project.closest(".sidebar-scroll").querySelector(openConfirmation);
				if (other && other !== panel) setRemoveConfirmation(other.closest(projectSelector), false);
				setRemoveConfirmation(project, panel.hidden, true);
			} else if (!panel.hidden) {
				setRemoveConfirmation(project, false, true);
				if (action === "confirm") {
					shiny.setInputValue("pr_project_remove", project.dataset.projectPath, { priority: "event" });
				}
			}
		});

		document.addEventListener("pointerdown", (event) => {
			const grip = event.target.closest?.(`.pr-root ${gripSelector}`);
			if (!grip || !event.isPrimary || event.button !== 0 || drag || saving) return;
			const tree = grip.closest(".sidebar-scroll");
			const source = grip.closest(projectSelector);
			if (!tree || !source) return;
			const projects = projectsIn(tree);
			if (projects.length < 2) return;
			try { tree.setPointerCapture(event.pointerId); } catch (_) { return; }
			event.preventDefault();
			drag = {
				tree, projects, source, pointerId: event.pointerId, active: false, frame: null,
				startX: event.clientX, startY: event.clientY, x: event.clientX, y: event.clientY,
			};
			source.classList.add("is-project-pressed");
		});
		document.addEventListener("pointermove", (event) => {
			if (drag?.pointerId !== event.pointerId) return;
			drag.x = event.clientX;
			drag.y = event.clientY;
			if (!drag.active) {
				if (Math.hypot(drag.x - drag.startX, drag.y - drag.startY) < 5) return;
				drag.active = true;
				drag.source.classList.add("is-project-dragging");
				drag.tree.classList.add("is-project-sorting");
			}
			scheduleGuide();
		});
		document.addEventListener("pointerup", (event) => finishDrag(event, true));
		document.addEventListener("pointercancel", (event) => finishDrag(event));
		document.addEventListener("lostpointercapture", (event) => {
			if (drag?.tree === event.target) finishDrag(event);
		});
		document.addEventListener("scroll", (event) => {
			if (drag?.tree === event.target) scheduleGuide();
		}, true);
		window.addEventListener("blur", () => finishDrag());

		document.addEventListener("keydown", (event) => {
			if (event.isComposing || event.defaultPrevented) return;
			if (event.key === "Escape" && drag) {
				event.preventDefault();
				finishDrag();
				return;
			}
			if (event.key === "Escape") {
				const project = event.target.closest?.(`.pr-root ${projectSelector}`);
				if (project?.querySelector(openConfirmation)) {
					event.preventDefault();
					setRemoveConfirmation(project, false, true);
					return;
				}
			}
			if (event.key === "Escape" && event.target.closest?.(".pr-root .search-panel.active")) {
				event.preventDefault();
				const button = document.getElementById("pr_toggle_search");
				button?.focus();
				button?.click();
				return;
			}
			const grip = event.target.closest?.(`.pr-root ${gripSelector}`);
			if (!grip || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
			event.preventDefault();
			if (drag || saving) return;
			const projects = projectsIn(grip.closest(".sidebar-scroll"));
			const source = grip.closest(projectSelector);
			const after = event.key === "ArrowDown";
			const group = projects[projects.indexOf(source) + (after ? 1 : -1)];
			saveMove(projects, source, { group, after });
		}, true);

		shiny.addCustomMessageHandler("pr_project_order_done", (_message) => { saving = false; });
		if (window.jQuery) {
			window.jQuery(document)
				.on("shiny:connected shiny:disconnected", () => { saving = false; finishDrag(); })
				.on("shiny:value", (event) => {
					const host = event.target;
					if (host?.id === "pr_search_panel") {
						requestAnimationFrame(() => {
							const button = document.getElementById("pr_toggle_search");
							if (!button) return;
							const opened = host.querySelector(".search-panel.active");
							const wasOpen = button.getAttribute("aria-expanded") === "true";
							button.setAttribute("aria-expanded", String(Boolean(opened)));
							if (opened && !wasOpen) opened.querySelector("input")?.focus();
						});
						return;
					}
					if (host?.id !== "pr_sidebar_threads" || (!drag && !saving)) return;
					const previous = host.querySelector(".sidebar-scroll");
					const top = previous?.scrollTop || 0;
					const grip = document.activeElement?.closest?.(gripSelector);
					const path = grip?.closest(projectSelector)?.dataset.projectPath;
					finishDrag();
					// Shiny 会换掉列表节点，恢复滚动及键盘操作焦点。
					requestAnimationFrame(() => {
						const tree = host.querySelector(".sidebar-scroll");
						if (!tree || tree === previous) return;
						tree.scrollTop = top;
						if (!path || document.activeElement !== document.body) return;
						const row = projectsIn(tree).find((item) => item.dataset.projectPath === path);
						const next = row?.querySelector(gripSelector);
						next?.focus({ preventScroll: true });
						next?.scrollIntoView({ block: "nearest", inline: "nearest" });
					});
				});
		}
	}

	// 绑定工作台事件，并委托处理重新渲染的设置表单。
	function bind() {
		if (document.body.dataset.prWorkspaceBound === "1") return;
		if (!window.Shiny?.addCustomMessageHandler) {
			setTimeout(bind, 60);
			return;
		}
		document.body.dataset.prWorkspaceBound = "1";
		const shiny = window.Shiny;
		let language = "zh-Hans";
		function translateLabels() {
			const langKey =
				language === "en"
					? "languageEn"
					: language === "zh-Hant"
						? "languageHant"
						: "languageHans";
			for (const label of document.querySelectorAll(
				".pr-root [data-language-hans]",
			)) {
				label.textContent = label.dataset[langKey];
			}
		}
		if (window.jQuery) {
			window
				.jQuery(document)
				.on("shiny:value", () => requestAnimationFrame(translateLabels));
		}
		shiny.addCustomMessageHandler("pr_workspace_appearance", (message) => {
			language = message.language || "zh-Hans";
			const root = document.querySelector(".pr-root");
			if (root) {
				root.dataset.workspaceLang = language;
				root.dataset.workspaceDensity = message.density || "normal";
				root.dataset.workspaceFont = message.font || "normal";
			}
			translateLabels();
		});
		shiny.addCustomMessageHandler("pr_draft", (message) => {
			if (key !== message.key) {
				save(key, field()?.value || "");
				key = message.key;
				setText(restore(key));
				close();
			}
			const status = document.getElementById("pr-workbench-queue");
			if (status)
				status.textContent = message.queued ? `排队 ${message.queued} 条` : "";
		});
		shiny.addCustomMessageHandler("pr_submitted", (message) => {
			if (message.sequence !== pending?.id) return;
			if (key === pending.key && field()?.value === pending.text) setText("");
			if (key !== pending.key && restore(pending.key) === pending.text)
				save(pending.key, "");
			pending = null;
		});
		shiny.addCustomMessageHandler("pr_insert", (message) =>
			insert(message.text, message.replace),
		);
		shiny.addCustomMessageHandler("pr_jump", (message) => {
			requestAnimationFrame(() =>
				requestAnimationFrame(() => {
					const node = Array.from(
						document.querySelectorAll(".pr-root .is-active [data-entry-id]"),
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
		shiny.addCustomMessageHandler("pr_completions", (message) => {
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
						"pr_completion_query",
						{ token, sequence: id },
						{ priority: "event" },
					),
				180,
			);
		});
		document.addEventListener("change", (event) => {
			if (event.target.closest?.("#pr_chat_attachments"))
				window.PiRustAgent?.syncComposeUi?.();
		});
		document.addEventListener(
			"keydown",
			(event) => {
				if (event.isComposing || event.keyCode === 229) return;
				if (event.target?.id === "pr_picker_path" && event.key === "Enter") {
					event.preventDefault();
					shiny.setInputValue("pr_picker_go", Date.now(), {
						priority: "event",
					});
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
			if (!event.target.closest?.(".pr-root")) return;
			const file = event.target.closest?.("[data-workspace-file]");
			if (file)
				shiny.setInputValue("pr_workspace_written", file.dataset.workspaceFile, {
					priority: "event",
				});
			if (
				!event.target.closest?.("#pr-workbench-completions, #pr_chat_draft")
			)
				close();
		});
		bindSidebar(shiny);
		bindSettings(shiny);

		document.addEventListener("selectionchange", () => {
			clearTimeout(quoteTimer);
			quoteTimer = setTimeout(showQuoteButton, 120);
		});
		window.addEventListener("scroll", removeQuoteButton, true);
	}
	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", bind, { once: true });
	} else {
		bind();
	}
})();
