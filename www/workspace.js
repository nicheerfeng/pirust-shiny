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
	let composerSkillBindings = {};
	let knownSkills = {};
	let compItems = [];
	let compActiveIdx = 0;
	let mirrorResizeObs = null;

	function resolveSkillPath(name) {
		if (!name) return "";
		if (composerSkillBindings[name]) return composerSkillBindings[name];
		if (knownSkills[name]) return knownSkills[name];
		const low = name.toLowerCase();
		for (const [k, v] of Object.entries(composerSkillBindings)) {
			if (k.toLowerCase() === low) return v;
		}
		for (const [k, v] of Object.entries(knownSkills)) {
			if (k.toLowerCase() === low) return v;
		}
		return "";
	}

	function ensureHighlightMirror() {
		const input = field();
		if (!input) return null;
		const parent = input.parentElement;
		if (!parent) return null;
		if (!parent.classList.contains("nb-compose-editor-wrap")) {
			parent.classList.add("nb-compose-editor-wrap");
			const mirror = document.createElement("div");
			mirror.className = "nb-compose-highlight-mirror";
			mirror.setAttribute("aria-hidden", "true");
			parent.insertBefore(mirror, input);
			input.addEventListener("scroll", () => {
				mirror.scrollTop = input.scrollTop;
				mirror.scrollLeft = input.scrollLeft;
			});
			if (typeof ResizeObserver === "function") {
				mirrorResizeObs?.disconnect();
				mirrorResizeObs = new ResizeObserver(() => {
					mirror.style.height = `${input.clientHeight}px`;
					mirror.scrollTop = input.scrollTop;
				});
				mirrorResizeObs.observe(input);
			}
			return mirror;
		}
		return parent.querySelector(".nb-compose-highlight-mirror");
	}

	function syncComposerHighlight() {
		const input = field();
		const mirror = ensureHighlightMirror();
		if (!input || !mirror) return;
		const text = input.value || "";
		const parts = [];
		const re = /(^|[^A-Za-z0-9_$\[/])(\$([A-Za-z0-9_.-]+))(?![A-Za-z0-9_.:-])/g;
		let lastIndex = 0;
		let match;
		while ((match = re.exec(text)) !== null) {
			const prefixChar = match[1] || "";
			const fullToken = match[2];
			const skillName = match[3];
			const tokenStart = match.index + prefixChar.length;
			if (!resolveSkillPath(skillName)) continue;
			if (tokenStart > lastIndex) {
				parts.push(document.createTextNode(text.slice(lastIndex, tokenStart)));
			}
			const mark = document.createElement("mark");
			mark.className = "nb-skill-hl";
			mark.textContent = fullToken;
			parts.push(mark);
			lastIndex = tokenStart + fullToken.length;
		}
		if (lastIndex < text.length) {
			parts.push(document.createTextNode(text.slice(lastIndex)));
		}
		if (!text || text.endsWith("\n")) {
			parts.push(document.createTextNode("\u200b"));
		}
		mirror.replaceChildren(...parts);
		mirror.style.height = `${input.clientHeight}px`;
		mirror.scrollTop = input.scrollTop;
		mirror.scrollLeft = input.scrollLeft;
	}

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
		compItems = [];
		compActiveIdx = 0;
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
	function attachmentField() {
		return document.querySelector(
			'#pr_chat_attachments[type="file"], #pr_chat_attachments input[type="file"]',
		);
	}
	function appendAttachmentFiles(rawFiles) {
		const input = attachmentField();
		if (!input || !rawFiles?.length || typeof DataTransfer === "undefined") return;
		const dt = new DataTransfer();
		for (const existing of Array.from(input.files || [])) {
			if (dt.items.length >= 6) break;
			dt.items.add(existing);
		}
		const stamp = new Date()
			.toTimeString()
			.slice(0, 8)
			.replace(/:/g, "");
		let seq = 1;
		for (const file of Array.from(rawFiles)) {
			if (dt.items.length >= 6) break;
			if (file.type?.startsWith("image/") && (!file.name || /^image\.\w+$/i.test(file.name))) {
				const ext = (file.type.split("/")[1] || "png").replace(/[^a-z0-9]/gi, "") || "png";
				const named = new File([file], `screenshot_${stamp}_${seq++}.${ext}`, {
					type: file.type,
					lastModified: file.lastModified || Date.now(),
				});
				dt.items.add(named);
			} else {
				dt.items.add(file);
			}
		}
		input.files = dt.files;
		input.dispatchEvent(new Event("change", { bubbles: true }));
		window.PiRustAgent?.syncComposeUi?.();
	}
	function submit() {
		const input = field();
		const text = input?.value || "";
		const uploads = attachmentField();
		const hasChips =
			document.querySelectorAll(
				".pr-root .nb-composer-img-item, .pr-root .attachment-chip",
			).length > 0;
		if (!text.trim() && !uploads?.files?.length && !hasChips) return;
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
			{ text, sequence: id, bindings: { ...composerSkillBindings } },
			{ priority: "event" },
		);
	}
	window.PiRustAgent = {
		...(window.PiRustAgent || {}),
		submitDraft: submit,
		syncComposerHighlight,
	};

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

		// 收集单张扩展卡片的启用状态与环境变量，校验通过后回传后端保存。
		const submitExtensionCard = (card) => {
			if (!card) return;
			const id = card.dataset.prExtId || "";
			if (!id) return;
			const enabled = Boolean(card.querySelector("[data-pr-ext-enabled]")?.checked);
			const env = {};
			const jsonBox = card.querySelector("[data-pr-ext-env-json]");
			if (jsonBox) {
				const raw = (jsonBox.value || "").trim();
				if (raw) {
					try {
						const parsed = JSON.parse(raw);
						if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
							throw new Error("必须是 JSON 对象");
						}
						jsonBox.classList.remove("is-invalid");
						for (const [k, v] of Object.entries(parsed)) {
							if (v !== null && v !== undefined && String(v).trim()) {
								env[k] = String(v).trim();
							}
						}
					} catch {
						jsonBox.classList.add("is-invalid");
						jsonBox.focus();
						return;
					}
				} else {
					jsonBox.classList.remove("is-invalid");
				}
			} else {
				for (const field of card.querySelectorAll("[data-pr-ext-env-key]")) {
					const keyName = field.dataset.prExtEnvKey || "";
					const val = (field.value || "").trim();
					if (keyName && val) env[keyName] = val;
				}
			}
			shiny.setInputValue(
				"pr_extension_save",
				{ id, enabled, env },
				{ priority: "event" },
			);
		};

		document.addEventListener("click", (event) => {
			const extBtn = event.target.closest?.(".pr-root [data-pr-ext-op]");
			if (extBtn) {
				const op = extBtn.dataset.prExtOp;
				const card = extBtn.closest("[data-pr-ext-card]");
				if (op === "toggle-secret") {
					const row = extBtn.closest(".ext-secret-row");
					const inputEl = row?.querySelector("input");
					if (inputEl) {
						const reveal = inputEl.type === "password";
						inputEl.type = reveal ? "text" : "password";
						extBtn.setAttribute("aria-pressed", String(reveal));
					}
					return;
				}
				if (op === "save" && card) {
					submitExtensionCard(card);
					return;
				}
			}
		});

		document.addEventListener("change", (event) => {
			const toggle = event.target?.closest?.(".pr-root [data-pr-ext-enabled]");
			if (!toggle) return;
			const card = toggle.closest("[data-pr-ext-card]");
			const label = toggle.closest(".ext-switch")?.querySelector(".ext-switch-text");
			if (label) label.textContent = toggle.checked ? "已启用" : "已停用";
			if (card) submitExtensionCard(card);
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
			if (event.key === "Escape" && event.target?.id === "pr_thread_search") {
				if (event.target.value) {
					event.preventDefault();
					event.target.value = "";
					event.target.dispatchEvent(new Event("input", { bubbles: true }));
				} else {
					event.target.blur();
				}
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
		document.addEventListener("click", event => {
			const tab = event.target.closest("[data-settings-tab]");
			const panel = tab?.closest(".settings-panel");
			if (!panel || tab.hasAttribute("aria-current")) return;
			const section = tab.dataset.settingsTab;
			panel.dataset.prSettingsSection = section;
			for (const item of panel.querySelectorAll("[data-settings-tab]")) {
				item.classList.toggle("is-active", item === tab);
				if (item === tab) item.setAttribute("aria-current", "page");
				else item.removeAttribute("aria-current");
			}
			for (const page of panel.querySelectorAll("[data-settings-page]")) {
				const show = page.dataset.settingsPage === section;
				page.hidden = !show;
				if (show && window.jQuery) window.jQuery(page).trigger("shown");
			}
			shiny.setInputValue("pr_settings_section", section, { priority: "event" });
		});
		let language = "zh-Hans";
		const english = new Map(Object.entries({
			"当前平台": "Current platform", "运行器": "Runtime", "状态": "Status", "就绪": "Ready", "不可用": "Unavailable",
			"决定「自动」时加载哪个可执行文件": "Determines which executable is used in automatic mode.",
			"自动（按当前系统）": "Automatic (current platform)", "左侧": "Left", "右侧": "Right", "标准": "Standard", "加大": "Large",
			"紧凑": "Compact", "信息密度": "Interface density", "对话字号": "Chat font size", "取消": "Cancel", "前往": "Go",
			"关闭": "Close", "折叠侧栏": "Collapse sidebar", "展开侧栏": "Expand sidebar", "调整侧栏宽度": "Resize sidebar",
			"拖动调整侧栏宽度": "Drag to resize the sidebar", "会话分支": "Conversation tree", "会话分支：切换或从历史节点继续": "Switch branches or continue from an earlier message",
			"输入本地目录路径或点击浏览选择": "Enter a local path or click Browse", "新文件夹名": "New folder name",
			"输入路径后回车或点「前往」": "Enter a path and press Enter or click Go", "这个目录下没有子文件夹": "This folder has no subfolders",
			"选择一个会话，或在项目目录内点击 + 新建会话": "Select a conversation or click + in a project to start one.",
			"搜索未归档会话的标题或正文…": "Search unarchived conversations…", "技能": "Skills", "选择会话": "Select a conversation",
			"输入任务；/ 查看命令，@ 引用文件，$ 提及技能...": "Enter a task; / for commands, @ for files, $ for skills...",
		}));
		const original = new WeakMap();
		function translateField(node, field) {
			const current = field === "text" ? node.textContent : node.getAttribute(field);
			if (!current) return;
			const fields = original.get(node) || {};
			const source = fields[field]?.shown === current ? fields[field].source : current;
			const translated = english.get(source) || (source.startsWith("已加载 ") ? `Loaded ${source.slice(4)}` : source.endsWith(" · 非本机平台") ? source.replace("非本机平台", "non-native platform") : null);
			if (!translated) return;
			const shown = language === "en" ? translated : source;
			fields[field] = { source, shown };
			original.set(node, fields);
			if (current === shown) return;
			if (field === "text") node.textContent = shown;
			else node.setAttribute(field, shown);
		}
		function translateLabels(scope) {
			const langKey = language === "en" ? "languageEn" : "languageHans";
			const root = scope || document.querySelector(".pr-root");
			if (!root) return;
			if (!scope) root.lang = language;
			for (const node of root.querySelectorAll(".settings-row-label,.settings-row-title,.settings-row-desc,.settings-pill,#pr_settings_panel option,.picker-empty,#pr_chat_renderer_placeholder,.picker-go,.pr-modal-btn")) {
				if (!node.children.length) translateField(node, "text");
			}
			for (const node of root.querySelectorAll("button[title],button[aria-label],[placeholder],[role=separator]")) {
				for (const field of ["title", "aria-label", "placeholder"]) translateField(node, field);
			}
			for (const label of root.querySelectorAll(
				"[data-language-hans]",
			)) {
				if (label.textContent !== label.dataset[langKey]) label.textContent = label.dataset[langKey];
			}
		}
		if (window.jQuery) {
			const dirty = new Set();
			let scheduled = false;
			window.jQuery(document).on("shiny:value", event => {
				if (!event.target.closest?.(".pr-root")) return;
				dirty.add(event.target);
				if (scheduled) return;
				scheduled = true;
				requestAnimationFrame(() => {
					scheduled = false;
					for (const output of dirty) if (output.isConnected) translateLabels(output);
					dirty.clear();
				});
			});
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
				const currentText = field()?.value || "";
				const hadKey = Boolean(key);
				if (hadKey) save(key, currentText);
				key = message.key;
				composerSkillBindings = {};
				const saved = restore(key);
				setText(hadKey ? saved : (saved || currentText));
				close();
				syncComposerHighlight();
			}
			const status = document.getElementById("pr-workbench-queue");
			if (status) {
				const items = Array.isArray(message.queued_items)
					? message.queued_items
					: [];
				status.replaceChildren();
				if (items.length) {
					const title = document.createElement("span");
					title.className = "pr-queue-title";
					title.textContent = `等待队列 (${items.length}/5)`;
					status.append(title);
					for (const item of items) {
						const chip = document.createElement("span");
						chip.className = "pr-queue-chip";
						if (item.thumb) {
							const thumb = document.createElement("img");
							thumb.className = "pr-queue-chip-thumb";
							thumb.src = item.thumb;
							thumb.alt = "";
							chip.append(thumb);
						}
						const label = document.createElement("span");
						label.className = "pr-queue-chip-text";
						label.textContent = item.label || "";
						label.title = item.label || "";
						const removeBtn = document.createElement("button");
						removeBtn.type = "button";
						removeBtn.className = "pr-queue-chip-remove";
						removeBtn.title = "取消此排队消息";
						removeBtn.setAttribute("aria-label", "取消此排队消息");
						removeBtn.setAttribute("data-pr-queue-remove", String(item.idx ?? 0));
						removeBtn.textContent = "×";
						chip.append(label, removeBtn);
						status.append(chip);
					}
				}
			}
		});
		shiny.addCustomMessageHandler("pr_submitted", (message) => {
			if (message.sequence !== pending?.id) return;
			composerSkillBindings = {};
			if (key === pending.key && field()?.value === pending.text) setText("");
			if (key !== pending.key && restore(pending.key) === pending.text)
				save(pending.key, "");
			pending = null;
			syncComposerHighlight();
		});
		shiny.addCustomMessageHandler("pr_insert", (message) => {
			insert(message.text, message.replace);
			syncComposerHighlight();
		});
		shiny.addCustomMessageHandler("pr_skill_catalog", (message) => {
			const nextKnown = {};
			for (const item of message.items || []) {
				if (item && item.enabled && item.name && item.path) {
					nextKnown[item.name] = item.path;
				}
			}
			knownSkills = nextKnown;
			syncComposerHighlight();
		});
		shiny.addCustomMessageHandler("pr_composer_restore", (message) => {
			const nextBindings =
				message && typeof message.skills === "object" && message.skills
					? { ...message.skills }
					: {};
			composerSkillBindings = nextBindings;
			const nextText = String(message?.text || "");
			setText(nextText, nextText.length);
			syncComposerHighlight();
			window.PiRustAgent?.syncComposeUi?.();
			field()?.focus();
		});
		shiny.addCustomMessageHandler("pr_composer_insert_skill", (message) => {
			const name = String(message?.name || "").trim();
			const path = String(message?.path || "").trim();
			if (!name) return;
			if (path) composerSkillBindings[name] = path;
			const input = field();
			if (!input) return;
			const pos = input.selectionStart ?? input.value.length;
			const before = input.value.slice(0, pos);
			const prefixSpace = before && !/\s$/.test(before) ? " " : "";
			insert(`${prefixSpace}$${name} `, false);
			syncComposerHighlight();
			window.PiRustAgent?.syncComposeUi?.();
			input.focus();
		});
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
		function chooseCompletion(item) {
			const input = field();
			if (!input || !current || !item) return;
			input.setSelectionRange(current.start, current.end);
			if (item.source === "skill" && item.skillName) {
				if (item.path) composerSkillBindings[item.skillName] = item.path;
				insert(`$${item.skillName} `);
			} else {
				const rawVal = String(item.value || item.label || "");
				insert(rawVal + (rawVal.endsWith("/") ? "" : " "));
			}
			syncComposerHighlight();
		}

		function setActiveCompIndex(nextIdx) {
			const host = panel();
			if (!host || !compItems.length) return;
			const len = compItems.length;
			compActiveIdx = ((nextIdx % len) + len) % len;
			const buttons = host.querySelectorAll(".pr-comp-item");
			buttons.forEach((btn, i) => {
				const active = i === compActiveIdx;
				btn.classList.toggle("is-active", active);
				if (active) btn.scrollIntoView({ block: "nearest" });
			});
		}

		shiny.addCustomMessageHandler("pr_completions", (message) => {
			const host = panel();
			if (!host || current?.id !== message.sequence) return;
			host.replaceChildren();
			compItems = Array.isArray(message.items) ? message.items : [];
			compActiveIdx = 0;
			compItems.forEach((item, idx) => {
				const button = document.createElement("button");
				button.type = "button";
				button.className = "pr-comp-item" + (idx === 0 ? " is-active" : "");

				const head = document.createElement("span");
				head.className = "pr-comp-row";
				const labelEl = document.createElement("span");
				labelEl.className = "pr-comp-label";
				labelEl.textContent = item.label || item.value || "";
				head.append(labelEl);
				if (item.group) {
					const groupEl = document.createElement("span");
					groupEl.className = "pr-comp-group";
					groupEl.textContent = item.group;
					head.append(groupEl);
				}
				button.append(head);

				if (item.description) {
					const descEl = document.createElement("span");
					descEl.className = "pr-comp-desc";
					descEl.textContent = item.description;
					button.append(descEl);
				}

				button.addEventListener("mouseenter", () => setActiveCompIndex(idx));
				button.addEventListener("mousedown", (event) => event.preventDefault());
				button.addEventListener("click", () => chooseCompletion(item));
				host.append(button);
			});
			host.hidden = !host.childElementCount;
		});
		document.addEventListener("input", (event) => {
			const input = field();
			if (event.target !== input || !input) return;
			syncComposerHighlight();
			if (writing) return;
			save(key, input.value);
			close();
			const end = input.selectionStart;
			const match = input.value.slice(0, end).match(/(?:^|\s)([@/#$][^\s]*)$/u);
			if (!match) return;
			const token = match[1];
			current = { id: ++sequence, start: end - token.length, end };
			const id = current.id;
			const delay = token[0] === "/" || token[0] === "$" ? 50 : 140;
			timer = setTimeout(
				() =>
					shiny.setInputValue(
						"pr_completion_query",
						{ token, sequence: id },
						{ priority: "event" },
					),
				delay,
			);
		});
		document.addEventListener("change", (event) => {
			if (
				event.target?.id === "pr_chat_attachments" ||
				event.target?.closest?.("#pr_chat_attachments")
			) {
				window.PiRustAgent?.syncComposeUi?.();
			}
		});
		document.addEventListener("paste", (event) => {
			const input = field();
			if (!input || event.target !== input) return;
			const items = Array.from(event.clipboardData?.items || []);
			const files = items
				.filter((item) => item.kind === "file")
				.map((item) => item.getAsFile())
				.filter(Boolean);
			if (!files.length) return;
			const hasText = items.some((item) => item.kind === "string" && item.type === "text/plain");
			if (!hasText) event.preventDefault();
			appendAttachmentFiles(files);
		});
		document.addEventListener("dragover", (event) => {
			const shell = event.target?.closest?.(".pr-root .chat-compose-shell");
			if (!shell) return;
			const types = Array.from(event.dataTransfer?.types || []);
			if (!types.includes("Files")) return;
			event.preventDefault();
			shell.querySelector(".chat-compose-card")?.classList.add("is-drag-over");
		});
		document.addEventListener("dragleave", (event) => {
			const box = event.target?.closest?.(".pr-root .chat-compose-card");
			if (!box) return;
			if (!box.contains(event.relatedTarget)) {
				box.classList.remove("is-drag-over");
			}
		});
		document.addEventListener("drop", (event) => {
			const shell = event.target?.closest?.(".pr-root .chat-compose-shell");
			if (!shell) return;
			const box = shell.querySelector(".chat-compose-card");
			box?.classList.remove("is-drag-over");
			const files = Array.from(event.dataTransfer?.files || []);
			if (!files.length) return;
			event.preventDefault();
			appendAttachmentFiles(files);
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
				const host = panel();
				const compOpen = !!(host && !host.hidden && compItems.length);
				if (event.key === "Escape" && compOpen) {
					event.preventDefault();
					event.stopImmediatePropagation();
					close();
					return;
				}
				if (compOpen && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
					event.preventDefault();
					event.stopImmediatePropagation();
					setActiveCompIndex(compActiveIdx + (event.key === "ArrowDown" ? 1 : -1));
					return;
				}
				if (compOpen && ((event.key === "Enter" && !event.shiftKey) || event.key === "Tab")) {
					event.preventDefault();
					event.stopImmediatePropagation();
					chooseCompletion(compItems[compActiveIdx] || compItems[0]);
					return;
				}
				if (event.key === "Escape") close();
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
		bindFileTreeWorkspace(shiny);

		document.addEventListener("selectionchange", () => {
			clearTimeout(quoteTimer);
			quoteTimer = setTimeout(showQuoteButton, 120);
		});
		window.addEventListener("scroll", removeQuoteButton, true);
	}

	// 侧栏单一状态机（懒挂载安全）：统一管理停靠、左拖缩放/折叠与窄容器自适应抽屉。
	function bindSidebarLayout() {
		const STORAGE_KEY = "pr.sidebar.layout";
		const NARROW_BREAKPOINT = 720;
		const DEFAULT_WIDTH = 288;
		const MIN_COMFORT_WIDTH = 200;
		const MAX_WIDTH = 460;
		const DRAG_VISUAL_MIN = 120;
		const DRAG_FOLD_PREVIEW = 175;
		const DRAG_FOLD_TRIGGER = 140;

		let prefs = { side: "left", width: DEFAULT_WIDTH, folded: false };
		try {
			const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
			if (raw && typeof raw === "object") {
				if (raw.side === "right") prefs.side = "right";
				if (Number.isFinite(raw.width)) prefs.width = Math.round(raw.width);
				if (typeof raw.folded === "boolean") prefs.folded = raw.folded;
			}
		} catch {
			/* Storage may be unavailable. */
		}
		const savePrefs = () => {
			try {
				localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
			} catch {
				/* Storage may be unavailable. */
			}
		};

		let drawerOpen = false;
		let gripDrag = null;
		let observedRoot = null;
		let resizeObs = null;
		let observedShell = null;
		let dockObs = null;
		let mountObs = null;

		const getShell = () => document.querySelector(".pr-root .pr-shell");
		const maxWidthFor = (shell) =>
			Math.min(MAX_WIDTH, Math.max(240, Math.floor((shell?.clientWidth || 720) * 0.52)));

		// 计算当前唯一侧栏状态：docked / expanded / collapsed / drawer-closed / drawer-open。
		function computeState(shell) {
			if (shell.dataset.lifeAiDocked === "1") {
				drawerOpen = false;
				return "docked";
			}
			const root = shell.closest(".pr-root") || shell;
			const w = Math.round(root.getBoundingClientRect().width || shell.clientWidth || 0);
			if (w > 0 && w <= NARROW_BREAKPOINT) {
				return drawerOpen ? "drawer-open" : "drawer-closed";
			}
			if (w > NARROW_BREAKPOINT) {
				drawerOpen = false;
			}
			return prefs.folded ? "collapsed" : "expanded";
		}

		// 延迟绑定容器尺寸与停靠属性观察器，彻底兼容 Shiny insert_ui 懒加载。
		function ensureObservers(shell) {
			const root = shell.closest(".pr-root") || shell;
			if (typeof ResizeObserver === "function" && observedRoot !== root) {
				resizeObs?.disconnect();
				observedRoot = root;
				resizeObs = new ResizeObserver(() => syncSidebarLayout());
				resizeObs.observe(root);
			}
			if (typeof MutationObserver === "function" && observedShell !== shell) {
				dockObs?.disconnect();
				observedShell = shell;
				dockObs = new MutationObserver(() => syncSidebarLayout());
				dockObs.observe(shell, {
					attributes: true,
					attributeFilter: ["data-life-ai-docked"],
				});
			}
		}

		// 将当前侧栏停靠方向、宽度与唯一状态同步到 DOM。
		function syncSidebarLayout() {
			const shell = getShell();
			if (!shell) return;
			ensureObservers(shell);
			shell.dataset.dock = prefs.side === "right" ? "right" : "left";
			if (!gripDrag) {
				const safeW = Math.round(
					Math.max(MIN_COMFORT_WIDTH, Math.min(maxWidthFor(shell), prefs.width || DEFAULT_WIDTH)),
				);
				shell.style.setProperty("--sidebar-width", `${safeW}px`);
			}
			const nextState = computeState(shell);
			shell.dataset.sidebarState = nextState;
			const posSelect = document.getElementById("pr_sidebar_position");
			if (posSelect && posSelect.value !== shell.dataset.dock) {
				posSelect.value = shell.dataset.dock;
			}
		}

		// 结束中间分隔条拖拽并按最终位置提交缩放或自动折叠。
		function endGripDrag(event = null, commit = false) {
			if (!gripDrag || (event && gripDrag.pointerId !== event.pointerId)) return;
			const { shell, grip, pointerId, startWidth, lastWidth } = gripDrag;
			gripDrag = null;
			grip.classList.remove("is-dragging");
			shell.classList.remove("is-folding-preview");
			document.body.style.userSelect = "";
			document.body.style.cursor = "";
			try {
				if (grip.hasPointerCapture?.(pointerId)) grip.releasePointerCapture(pointerId);
			} catch {
				/* Ignore release error. */
			}
			if (commit) {
				if (lastWidth < DRAG_FOLD_PREVIEW) {
					prefs.folded = true;
					prefs.width = Math.max(220, Math.round(startWidth));
				} else {
					prefs.folded = false;
					prefs.width = Math.round(
						Math.max(MIN_COMFORT_WIDTH, Math.min(maxWidthFor(shell), lastWidth)),
					);
				}
				savePrefs();
			}
			syncSidebarLayout();
		}

		// 事件委托：展开/抽屉切换、遮罩收起与选会话后自动收起抽屉。
		document.addEventListener("click", (event) => {
			const shell = getShell();
			if (!shell) return;
			const state = shell.dataset.sidebarState || computeState(shell);
			if (event.target.closest?.("#pr_side_show")) {
				if (state === "drawer-closed") {
					drawerOpen = true;
				} else if (state === "drawer-open") {
					drawerOpen = false;
				} else if (state === "collapsed") {
					prefs.folded = false;
					savePrefs();
				}
				syncSidebarLayout();
				return;
			}
			if (event.target.closest?.("#pr_drawer_backdrop")) {
				if (drawerOpen) {
					drawerOpen = false;
					syncSidebarLayout();
				}
				return;
			}
			if (state === "drawer-open" && event.target.closest?.(".thread-main[data-thread-select]")) {
				drawerOpen = false;
				syncSidebarLayout();
			}
		});

		// 事件委托：中间分隔条左拖缩窄/自动折叠、右拖展宽。
		document.addEventListener("pointerdown", (event) => {
			const grip = event.target.closest?.("#pr_side_grip");
			if (!grip || !event.isPrimary || event.button !== 0) return;
			const shell = grip.closest(".pr-shell");
			if (!shell || shell.dataset.sidebarState !== "expanded") return;
			const sidebar = shell.querySelector(":scope > .pr-sidebar");
			if (!sidebar) return;
			const startWidth = Math.round(sidebar.getBoundingClientRect().width) || DEFAULT_WIDTH;
			gripDrag = {
				shell,
				grip,
				pointerId: event.pointerId,
				startX: event.clientX,
				startWidth,
				lastWidth: startWidth,
				direction: shell.dataset.dock === "right" ? -1 : 1,
			};
			try {
				grip.setPointerCapture(event.pointerId);
			} catch {
				/* Fall back to document listeners. */
			}
			grip.classList.add("is-dragging");
			document.body.style.userSelect = "none";
			document.body.style.cursor = "col-resize";
			event.preventDefault();
		});

		document.addEventListener("pointermove", (event) => {
			if (!gripDrag || gripDrag.pointerId !== event.pointerId) return;
			const rawWidth = gripDrag.startWidth + gripDrag.direction * (event.clientX - gripDrag.startX);
			if (rawWidth < DRAG_FOLD_TRIGGER) {
				prefs.folded = true;
				prefs.width = Math.max(220, Math.round(gripDrag.startWidth));
				savePrefs();
				endGripDrag(null, false);
				return;
			}
			const maxW = maxWidthFor(gripDrag.shell);
			const nextW = Math.round(Math.max(DRAG_VISUAL_MIN, Math.min(maxW, rawWidth)));
			gripDrag.lastWidth = nextW;
			gripDrag.shell.style.setProperty("--sidebar-width", `${nextW}px`);
			gripDrag.shell.classList.toggle("is-folding-preview", nextW < DRAG_FOLD_PREVIEW);
		});

		document.addEventListener("pointerup", (event) => endGripDrag(event, true));
		document.addEventListener("pointercancel", (event) => endGripDrag(event, false));
		window.addEventListener("blur", () => endGripDrag(null, false));

		// 键盘交互：窄抽屉下 Esc 仅关闭抽屉不关外层浮窗；分隔条聚焦支持方向键调宽/折叠。
		document.addEventListener(
			"keydown",
			(event) => {
				const shell = getShell();
				if (!shell) return;
				if (event.key === "Escape" && shell.dataset.sidebarState === "drawer-open") {
					event.preventDefault();
					event.stopImmediatePropagation();
					drawerOpen = false;
					syncSidebarLayout();
					return;
				}
				if (event.target?.id === "pr_side_grip" && ["ArrowLeft", "ArrowRight"].includes(event.key)) {
					if (shell.dataset.sidebarState !== "expanded") return;
					event.preventDefault();
					const dir = shell.dataset.dock === "right" ? -1 : 1;
					const cur = shell.querySelector(":scope > .pr-sidebar")?.offsetWidth || prefs.width || DEFAULT_WIDTH;
					const next = cur + dir * (event.key === "ArrowRight" ? 16 : -16);
					if (next < DRAG_FOLD_TRIGGER) {
						prefs.folded = true;
						prefs.width = Math.max(220, Math.round(cur));
					} else {
						prefs.width = Math.round(Math.max(MIN_COMFORT_WIDTH, Math.min(maxWidthFor(shell), next)));
					}
					savePrefs();
					syncSidebarLayout();
				}
			},
			true,
		);

		// 设置面板左右停靠选项变更委托。
		document.addEventListener("change", (event) => {
			if (event.target?.id !== "pr_sidebar_position") return;
			prefs.side = event.target.value === "right" ? "right" : "left";
			savePrefs();
			syncSidebarLayout();
		});
		if (window.jQuery) {
			window.jQuery(document).on("shiny:value", (event) => {
				if (event.target?.id === "pr_settings_panel") {
					requestAnimationFrame(syncSidebarLayout);
				}
			});
		}

		// 若脚本执行时 .pr-shell 尚未插入（如 Shiny insert_ui），自动等待节点挂载后接管。
		if (getShell()) {
			syncSidebarLayout();
		} else if (typeof MutationObserver === "function" && document.body) {
			mountObs = new MutationObserver(() => {
				if (!getShell()) return;
				mountObs.disconnect();
				mountObs = null;
				syncSidebarLayout();
			});
			mountObs.observe(document.body, { childList: true, subtree: true });
		}
		document.addEventListener("life:mounted", (event) => {
			if (!event?.detail || event.detail === "ai_agent") syncSidebarLayout();
		});
		window.addEventListener("resize", syncSidebarLayout);

		window.PiRustAgent = {
			...(window.PiRustAgent || {}),
			syncSidebarLayout,
		};
	}

	// 侧栏「对话 / 文件树」切换、目录树点击与右键复制路径、分栏拖拽与在线保存。
	function bindFileTreeWorkspace(shiny) {
		const SPLIT_STORAGE_KEY = "pr.workbench.splitPct";
		bindSidebarLayout();
		const clampSplit = (pct) => Math.min(72, Math.max(25, pct));

		function applySavedSplit() {
			const main = document.querySelector(".pr-root .pr-main");
			if (!main) return;
			try {
				const raw = parseFloat(localStorage.getItem(SPLIT_STORAGE_KEY) || "");
				if (Number.isFinite(raw)) {
					main.style.setProperty("--pr-split-left", `${clampSplit(raw).toFixed(2)}%`);
				}
			} catch {
				/* Storage may be unavailable. */
			}
		}
		applySavedSplit();

		function setSideMode(mode, notify = true) {
			const next = mode === "files" ? "files" : "chat";
			const shell = document.querySelector(".pr-root .pr-shell");
			if (!shell) return;
			shell.dataset.sideMode = next;
			// 兼容宿主将 .pr-sidebar 停靠在 .pr-shell 外部共享左栏的场景。
			for (const btn of document.querySelectorAll(".pr-root [data-pr-side-mode]")) {
				const active = btn.dataset.prSideMode === next;
				btn.classList.toggle("is-active", active);
				btn.setAttribute("aria-pressed", String(active));
			}
			for (const pane of document.querySelectorAll(".pr-root [data-pr-side-pane]")) {
				const show = pane.dataset.prSidePane === next;
				pane.hidden = !show;
				if (show && window.jQuery) {
					window.jQuery(pane).trigger("shown");
				}
			}
			const reader = document.getElementById("pr_file_reader_pane");
			const handle = document.getElementById("pr_split_handle");
			if (reader) {
				reader.hidden = next !== "files";
				if (next === "files" && window.jQuery) {
					window.jQuery(reader).trigger("shown");
				}
			}
			if (handle) handle.hidden = next !== "files";
			applySavedSplit();
			if (notify) {
				shiny.setInputValue("pr_side_mode", next, { priority: "event" });
			}
		}

		function copyText(text) {
			if (!text) return Promise.resolve(false);
			if (navigator.clipboard?.writeText) {
				return navigator.clipboard.writeText(text).then(
					() => true,
					() => fallbackCopy(text),
				);
			}
			return Promise.resolve(fallbackCopy(text));
		}

		function fallbackCopy(text) {
			try {
				const ta = document.createElement("textarea");
				ta.value = text;
				ta.setAttribute("readonly", "");
				ta.style.position = "fixed";
				ta.style.opacity = "0";
				document.body.appendChild(ta);
				ta.select();
				const ok = document.execCommand("copy");
				ta.remove();
				return ok;
			} catch {
				return false;
			}
		}

		function closeContextMenu() {
			const menu = document.getElementById("pr-ft-context-menu");
			if (menu) menu.hidden = true;
		}

		function openContextMenu(row, clientX, clientY) {
			const menu = document.getElementById("pr-ft-context-menu");
			if (!menu || !row) return;
			menu.dataset.absPath = row.dataset.absPath || "";
			menu.dataset.rel = row.dataset.rel || "";
			menu.hidden = false;
			const rect = menu.getBoundingClientRect();
			const left = Math.min(clientX, Math.max(8, window.innerWidth - rect.width - 8));
			const top = Math.min(clientY, Math.max(8, window.innerHeight - rect.height - 8));
			menu.style.left = `${left}px`;
			menu.style.top = `${top}px`;
		}

		function submitEditorSave() {
			const box = document.getElementById("pr_ft_edit_text");
			if (!box) return;
			shiny.setInputValue(
				"pr_ft_save_payload",
				{ rel: box.dataset.ftRel, root: box.dataset.ftRoot, version: box.dataset.ftVersion, content: box.value },
				{ priority: "event" },
			);
		}

		shiny.addCustomMessageHandler("pr_side_mode_set", (msg) => {
			if (msg && msg.mode) setSideMode(msg.mode, false);
		});

		document.addEventListener("click", (event) => {
			const root = event.target.closest?.(".pr-root");
			if (!root) {
				closeContextMenu();
				return;
			}

			const ctxBtn = event.target.closest?.("#pr-ft-context-menu [data-pr-ft-ctx-op]");
			if (ctxBtn) {
				const menu = document.getElementById("pr-ft-context-menu");
				const op = ctxBtn.dataset.prFtCtxOp;
				const absPath = menu?.dataset.absPath || "";
				closeContextMenu();
				if (op === "copy_abs" && absPath) {
					copyText(absPath).then((ok) => {
						if (ok) shiny.setInputValue("pr_ft_copied", absPath, { priority: "event" });
					});
				}
				return;
			}

			closeContextMenu();

			const modeBtn = event.target.closest?.("[data-pr-side-mode]");
			if (modeBtn) {
				setSideMode(modeBtn.dataset.prSideMode, true);
				return;
			}

			const saveBtn = event.target.closest?.("[data-pr-ft-save]");
			if (saveBtn) {
				submitEditorSave();
				return;
			}

			const vrow = event.target.closest?.(".pr-root .vtree .vt-row[data-rel]");
			if (vrow) {
				const rel = vrow.dataset.rel || "";
				if (vrow.dataset.dir === "1") {
					shiny.setInputValue("pr_ft_toggle", rel, { priority: "event" });
				} else {
					const tree = vrow.closest(".vtree");
					if (tree) {
						tree.querySelectorAll(".vt-file.active").forEach((el) => el.classList.remove("active"));
					}
					vrow.classList.add("active");
					shiny.setInputValue("pr_ft_open", rel, { priority: "event" });
				}
			}
		});

		document.addEventListener("contextmenu", (event) => {
			const vrow = event.target.closest?.(".pr-root .vtree .vt-row[data-abs-path]");
			if (!vrow) return;
			event.preventDefault();
			openContextMenu(vrow, event.clientX, event.clientY);
		});

		document.addEventListener(
			"keydown",
			(event) => {
				if (event.key === "Escape") closeContextMenu();
				if (
					event.target?.id === "pr_ft_edit_text" &&
					(event.ctrlKey || event.metaKey) &&
					event.key.toLowerCase() === "s"
				) {
					event.preventDefault();
					submitEditorSave();
				}
			},
			true,
		);

		window.addEventListener("scroll", closeContextMenu, true);

		// 分栏分隔条拖拽调节左右宽度
		let splitDrag = null;
		document.addEventListener("pointerdown", (event) => {
			const handle = event.target.closest?.("#pr_split_handle");
			if (!handle || !event.isPrimary || event.button !== 0) return;
			const main = handle.closest(".pr-main");
			if (!main) return;
			try {
				handle.setPointerCapture(event.pointerId);
			} catch {
				return;
			}
			event.preventDefault();
			splitDrag = { handle, main, pointerId: event.pointerId, lastPct: 50 };
			handle.classList.add("is-dragging");
			document.body.style.userSelect = "none";
		});

		document.addEventListener("pointermove", (event) => {
			if (!splitDrag || splitDrag.pointerId !== event.pointerId) return;
			const rect = splitDrag.main.getBoundingClientRect();
			if (rect.width <= 0) return;
			const pct = clampSplit(((event.clientX - rect.left) / rect.width) * 100);
			splitDrag.lastPct = pct;
			splitDrag.main.style.setProperty("--pr-split-left", `${pct.toFixed(2)}%`);
		});

		function endSplitDrag(event) {
			if (!splitDrag || (event && splitDrag.pointerId !== event.pointerId)) return;
			const { handle, lastPct, pointerId } = splitDrag;
			splitDrag = null;
			handle.classList.remove("is-dragging");
			document.body.style.userSelect = "";
			if (handle.hasPointerCapture?.(pointerId)) {
				handle.releasePointerCapture(pointerId);
			}
			try {
				localStorage.setItem(SPLIT_STORAGE_KEY, String(lastPct.toFixed(2)));
			} catch {
				/* Storage may be unavailable. */
			}
		}
		document.addEventListener("pointerup", endSplitDrag);
		document.addEventListener("pointercancel", endSplitDrag);
	}
	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", bind, { once: true });
	} else {
		bind();
	}
})();
