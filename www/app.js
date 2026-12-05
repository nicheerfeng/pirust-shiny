/* Pi Rust 工作台前端脚本：模型选择器、发送接管、行内重命名、懒加载就绪握手。 */
(() => {
	function ready(fn) {
		if (
			!window.Shiny ||
			typeof window.Shiny.addCustomMessageHandler !== "function"
		) {
			setTimeout(() => {
				ready(fn);
			}, 60);
			return;
		}
		fn();
	}
	ready(() => {
		if (window.__prAppBound) return;
		window.__prAppBound = true;

		window.Shiny.addCustomMessageHandler("pr_clear_attachments", (msg) => {
			var host = document.getElementById(msg.input_id || "pr_chat_attachments");
			if (!host) return;
			var field = host.querySelector('input[type="file"]') || host;
			if (field && field.type === "file") field.value = "";
		});

		// ── 模型选择器：搜索 + 列表 ────────────────────────────────
		var modelCatalog = [];
		function hydrateModelCatalog() {
			try {
				var seed = document.getElementById("pr-model-catalog-data");
				if (seed && seed.textContent) {
					modelCatalog = JSON.parse(seed.textContent).items || [];
					return true;
				}
			} catch (err) {
				modelCatalog = [];
			}
			return false;
		}
		hydrateModelCatalog();

		function modelSelect() {
			return document.getElementById("pr_model");
		}
		function modelLabelNode() {
			return document.querySelector(".pr-root .model-picker-label");
		}
		function syncModelLabel() {
			if (!modelCatalog.length) hydrateModelCatalog();
			var sel = modelSelect(),
				label = modelLabelNode();
			if (!sel || !label) return;
			var hit = modelCatalog.find((i) => i.key === sel.value);
			label.textContent = hit ? hit.name : sel.value || "选择模型";
		}
		function renderModelList(query) {
			if (!modelCatalog.length) hydrateModelCatalog();
			var list = document.getElementById("pr-model-list");
			if (!list) return;
			var q = (query || "").trim().toLowerCase();
			var items = modelCatalog.filter(
				(i) =>
					!q ||
					i.name.toLowerCase().includes(q) ||
					i.provider.toLowerCase().includes(q) ||
					i.id.toLowerCase().includes(q),
			);
			var sel = modelSelect();
			list.replaceChildren();
			if (!items.length) {
				var empty = document.createElement("div");
				empty.className = "model-empty";
				empty.textContent = "没有匹配的模型";
				list.append(empty);
				return;
			}
			items.forEach((item) => {
				var row = document.createElement("button");
				row.type = "button";
				row.className =
					"model-item" + (sel && sel.value === item.key ? " is-active" : "");
				row.setAttribute("role", "option");
				var name = document.createElement("span");
				name.className = "model-item-name";
				name.textContent = item.name;
				var meta = document.createElement("span");
				meta.className = "model-item-meta";
				meta.textContent = item.provider + " / " + item.id;
				row.append(name, meta);
				row.addEventListener("click", () => {
					var target = modelSelect();
					if (target) {
						target.value = item.key;
						target.dispatchEvent(new Event("change", { bubbles: true }));
					}
					window.Shiny.setInputValue("pr_model", item.key, {
						priority: "event",
					});
					syncModelLabel();
					closeModelPicker();
				});
				list.append(row);
			});
		}
		function openModelPicker() {
			var pop = document.getElementById("pr-model-picker-pop");
			var btn = document.getElementById("pr-model-picker-btn");
			if (!pop) return;
			if (!modelCatalog.length) hydrateModelCatalog();
			if (!modelCatalog.length && window.Shiny) {
				window.Shiny.setInputValue("pr_model_catalog_request", Date.now(), {
					priority: "event",
				});
			}
			pop.hidden = false;
			if (btn) btn.setAttribute("aria-expanded", "true");
			var search = pop.querySelector(".model-search");
			if (search) {
				search.value = "";
				search.focus();
			}
			renderModelList("");
		}
		function closeModelPicker() {
			var pop = document.getElementById("pr-model-picker-pop");
			var btn = document.getElementById("pr-model-picker-btn");
			if (pop) pop.hidden = true;
			if (btn) btn.setAttribute("aria-expanded", "false");
		}
		document.addEventListener("click", (e) => {
			if (e.target.closest?.("#pr-model-picker-btn")) {
				var pop = document.getElementById("pr-model-picker-pop");
				if (pop && pop.hidden) openModelPicker();
				else closeModelPicker();
				return;
			}
			if (!e.target.closest?.(".pr-root .model-picker")) closeModelPicker();
		});
		document.addEventListener("input", (e) => {
			if (
				e.target.classList &&
				e.target.classList.contains("model-search") &&
				e.target.closest?.(".pr-root")
			) {
				renderModelList(e.target.value);
			}
		});
		document.addEventListener("keydown", (e) => {
			if (e.key === "Escape") closeModelPicker();
		});
		window.Shiny.addCustomMessageHandler("pr_model_catalog", (msg) => {
			modelCatalog = msg.items || [];
			syncModelLabel();
			var pop = document.getElementById("pr-model-picker-pop");
			if (pop && !pop.hidden) {
				var search = pop.querySelector(".model-search");
				renderModelList(search ? search.value : "");
			}
		});
		if (!window.__prModelLabelTimer) {
			window.__prModelLabelTimer = setInterval(syncModelLabel, 400);
		}

		window.Shiny.addCustomMessageHandler("pr_copy_text", (msg) => {
			if (msg.text && navigator.clipboard)
				navigator.clipboard.writeText(msg.text);
		});
		window.Shiny.addCustomMessageHandler("pr_compose_extra", (msg) => {
			var node = document.querySelector(".pr-root .compose-context");
			if (!node) return;
			node.textContent = msg.context || "";
			node.title = msg.detail || "";
		});

		function submitDraft() {
			window.PiRustAgent?.submitDraft?.();
		}

		document.addEventListener(
			"keydown",
			(e) => {
				if (
					e.target &&
					e.target.id === "pr_chat_draft" &&
					e.key === "Enter" &&
					!e.shiftKey &&
					!e.isComposing &&
					e.keyCode !== 229
				) {
					e.preventDefault();
					submitDraft();
				}
			},
			true,
		);

		document.addEventListener(
			"click",
			(e) => {
				if (e.target.closest?.("#pr_chat_compose_action")) {
					var btn = document.getElementById("pr_chat_compose_action");
					if (btn && btn.dataset.generating === "1") return;
					submitDraft();
				}
			},
			false,
		);

		// 行内重命名：点铅笔后标题变成输入框，Enter 提交，Esc/失焦取消
		function startInlineRename(btn) {
			var row = btn.closest(".thread-row");
			if (!row) return;
			var label = row.querySelector(".thread-title-text");
			if (!label || row.querySelector(".thread-rename-input")) return;
			var sid = row.getAttribute("data-sid") || "";
			var original = label.textContent;
			var field = document.createElement("input");
			field.type = "text";
			field.className = "thread-rename-input";
			field.value = original;
			field.maxLength = 100;
			label.replaceWith(field);
			field.focus();
			field.select();
			var done = false;
			function finish(commit) {
				if (done) return;
				done = true;
				var value = (field.value || "").trim();
				var span = document.createElement("span");
				span.className = "thread-title-text";
				span.textContent = commit && value ? value : original;
				field.replaceWith(span);
				if (commit && value && value !== original) {
					window.Shiny.setInputValue(
						"pr_thread_rename",
						{ sid: sid, value: value },
						{ priority: "event" },
					);
				}
			}
			field.addEventListener("keydown", (event) => {
				if (event.key === "Enter") {
					event.preventDefault();
					finish(true);
				} else if (event.key === "Escape") {
					event.preventDefault();
					finish(false);
				}
				event.stopPropagation();
			});
			field.addEventListener("blur", () => {
				finish(true);
			});
			field.addEventListener("click", (event) => {
				event.stopPropagation();
			});
		}
		window.PiRustAgent = {
			...(window.PiRustAgent || {}),
			startInlineRename: startInlineRename,
		};

		document.addEventListener(
			"click",
			(e) => {
				if (!e.target.closest?.(".pr-root")) return;
				var renameBtn = e.target.closest?.(".thread-row-action-rename");
				if (renameBtn) {
					e.preventDefault();
					e.stopPropagation();
					startInlineRename(renameBtn);
				}
			},
			true,
		);

		// ── 懒加载就绪握手：DOM 与所有 custom handler 就位后再通知后端 sync_client ──
		function signalClientReady() {
			var host = document.getElementById("pr_chat_renderer_host");
			if (!host) return false;
			if (
				!window.PiRustAgent?.syncComposeUi ||
				document.body.dataset.prWorkspaceBound !== "1"
			) {
				return false;
			}
			hydrateModelCatalog();
			syncModelLabel();
			window.PiRustAgent.syncComposeUi();
			if (host.dataset.prReadySent !== "1" && window.Shiny?.setInputValue) {
				host.dataset.prReadySent = "1";
				window.Shiny.setInputValue("pr_client_ready", Date.now(), {
					priority: "event",
				});
			}
			return true;
		}
		var readyTries = 0;
		function pollReady() {
			if (signalClientReady() || readyTries >= 120) return;
			readyTries += 1;
			setTimeout(pollReady, 40);
		}
		pollReady();
		if (window.jQuery) {
			window.jQuery(document).on("shiny:value", (event) => {
				if (event.target?.id === "ai_agent_host") {
					readyTries = 0;
					pollReady();
				}
			});
		}
	});
})();

/* 复制与下载：工具卡、本轮写入行与导出共用；与上面的 ready 循环互不依赖。 */
(() => {
	function boot() {
		if (
			!window.Shiny ||
			typeof window.Shiny.addCustomMessageHandler !== "function"
		) {
			setTimeout(boot, 60);
			return;
		}
		if (window.__prDownloadBound) return;
		window.__prDownloadBound = true;
		window.Shiny.addCustomMessageHandler("pr_download", (msg) => {
			var blob = new Blob([msg.content || ""], {
				type: msg.mime || "text/plain",
			});
			var url = URL.createObjectURL(blob);
			var link = document.createElement("a");
			link.href = url;
			link.download = msg.name || "export.txt";
			document.body.appendChild(link);
			link.click();
			link.remove();
			setTimeout(() => {
				URL.revokeObjectURL(url);
			}, 1000);
		});
		document.addEventListener("click", (event) => {
			if (!event.target.closest?.(".pr-root")) return;
			var chip = event.target.closest?.("[data-copy-text]");
			if (!chip) return;
			var text = chip.getAttribute("data-copy-text") || "";
			if (!text) return;
			if (navigator.clipboard) navigator.clipboard.writeText(text);
			chip.classList.add("is-copied");
			setTimeout(() => {
				chip.classList.remove("is-copied");
			}, 900);
		});
	}
	boot();
})();
