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

		function attachmentInput() {
			return document.querySelector(
				'#pr_chat_attachments[type="file"], #pr_chat_attachments input[type="file"]',
			);
		}
		window.Shiny.addCustomMessageHandler("pr_clear_attachments", (_msg) => {
			var field = attachmentInput();
			if (!field) return;
			field.value = "";
			var group = field.closest(".input-group");
			var text = group ? group.querySelector('input[type="text"]') : null;
			if (text) text.value = "";
			var bar = field
				.closest(".shiny-input-container")
				?.querySelector(".progress-bar");
			if (bar) {
				bar.style.width = "0%";
				bar.style.visibility = "hidden";
			}
			window.PiRustAgent?.syncComposeUi?.();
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
		function closeImageMenu() {
			var menu = document.getElementById("pr-img-context-menu");
			if (menu) menu.hidden = true;
		}
		function openLightbox(src, name) {
			var box = document.getElementById("pr-lightbox");
			var img = box ? box.querySelector(".pr-lightbox-img") : null;
			if (!box || !img || !src) return;
			var titleEl = box.querySelector(".pr-lightbox-title");
			if (titleEl) titleEl.textContent = name || "图片预览";
			img.alt = name || "图片预览";
			img.src = src;
			box.hidden = false;
		}
		function closeLightbox() {
			var box = document.getElementById("pr-lightbox");
			if (!box) return;
			box.hidden = true;
			var img = box.querySelector(".pr-lightbox-img");
			if (img) img.removeAttribute("src");
		}
		function notifyImageCopy(ok, reason) {
			window.Shiny?.setInputValue(
				"pr_img_copied",
				{ ok: Boolean(ok), reason: reason || "", ts: Date.now() },
				{ priority: "event" },
			);
		}
		async function imageToPngBlob(src, imgEl) {
			try {
				var resp = await fetch(src);
				var rawBlob = await resp.blob();
				if (rawBlob.type === "image/png") return rawBlob;
				if (typeof createImageBitmap === "function") {
					var bmp = await createImageBitmap(rawBlob);
					try {
						var c1 = document.createElement("canvas");
						c1.width = bmp.width;
						c1.height = bmp.height;
						c1.getContext("2d").drawImage(bmp, 0, 0);
						return await new Promise((resolve, reject) =>
							c1.toBlob((b) => (b ? resolve(b) : reject(new Error("PNG encode failed"))), "image/png"),
						);
					} finally {
						bmp.close?.();
					}
				}
			} catch (_fetchErr) {
				// Fall back to rendering the loaded <img> element into an offscreen canvas.
			}
			var el = imgEl;
			if (!el || !el.complete || !el.naturalWidth) {
				el = await new Promise((resolve, reject) => {
					var tmp = new Image();
					tmp.crossOrigin = "anonymous";
					tmp.onload = () => resolve(tmp);
					tmp.onerror = () => reject(new Error("图片加载失败"));
					tmp.src = src;
				});
			}
			var canvas = document.createElement("canvas");
			canvas.width = el.naturalWidth || el.width || 1;
			canvas.height = el.naturalHeight || el.height || 1;
			canvas.getContext("2d").drawImage(el, 0, 0);
			return await new Promise((resolve, reject) =>
				canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("PNG 编码失败"))), "image/png"),
			);
		}
		async function copyImageToClipboard(src, imgEl) {
			if (!src) return;
			if (!navigator.clipboard || typeof navigator.clipboard.write !== "function" || typeof ClipboardItem === "undefined") {
				notifyImageCopy(false, "浏览器剪贴板 API 不可用");
				return;
			}
			try {
				var pngBlob = await imageToPngBlob(src, imgEl);
				await navigator.clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
				notifyImageCopy(true, "");
			} catch (err) {
				notifyImageCopy(false, err?.message || "写入剪贴板被拒绝");
			}
		}
		document.addEventListener("keydown", (e) => {
			if (e.key === "Escape") {
				closeModelPicker();
				closeImageMenu();
				closeLightbox();
			}
		});
		window.addEventListener("scroll", closeImageMenu, true);
		document.addEventListener("contextmenu", (e) => {
			if (!e.target.closest?.(".pr-root")) return;
			var imgTarget = null;
			var trigger = e.target.closest?.("[data-lightbox-src], .nb-chat-host img, #pr-lightbox .pr-lightbox-img");
			if (!trigger) return;
			if (trigger.tagName === "IMG") {
				imgTarget = trigger;
			} else {
				imgTarget = trigger.querySelector("img");
			}
			var src = trigger.getAttribute("data-lightbox-src") || imgTarget?.getAttribute("src") || "";
			if (!src) return;
			e.preventDefault();
			var ftMenu = document.getElementById("pr-ft-context-menu");
			if (ftMenu) ftMenu.hidden = true;
			var menu = document.getElementById("pr-img-context-menu");
			if (!menu) return;
			var inLightbox = Boolean(e.target.closest?.("#pr-lightbox"));
			var previewItem = menu.querySelector("[data-pr-img-ctx-op='preview']");
			if (previewItem) previewItem.hidden = inLightbox;
			menu.dataset.imgSrc = src;
			menu.dataset.imgName = imgTarget?.getAttribute("alt") || "";
			menu.hidden = false;
			var rect = menu.getBoundingClientRect();
			var left = Math.min(e.clientX, Math.max(8, window.innerWidth - rect.width - 8));
			var top = Math.min(e.clientY, Math.max(8, window.innerHeight - rect.height - 8));
			menu.style.left = left + "px";
			menu.style.top = top + "px";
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
		document.addEventListener("change", (e) => {
			if (e.target && e.target.id === "pr_model") syncModelLabel();
		});
		if (!window.__prModelLabelTimer) {
			window.__prModelLabelTimer = setInterval(syncModelLabel, 400);
		}
		document.addEventListener("click", (e) => {
			if (!e.target.closest?.(".pr-root")) {
				closeImageMenu();
				return;
			}
			var imgCtxBtn = e.target.closest?.("#pr-img-context-menu [data-pr-img-ctx-op]");
			if (imgCtxBtn) {
				var menu = document.getElementById("pr-img-context-menu");
				var op = imgCtxBtn.getAttribute("data-pr-img-ctx-op");
				var ctxSrc = menu?.dataset.imgSrc || "";
				var ctxName = menu?.dataset.imgName || "";
				closeImageMenu();
				if (op === "copy" && ctxSrc) {
					copyImageToClipboard(ctxSrc, null);
				} else if (op === "preview" && ctxSrc) {
					openLightbox(ctxSrc, ctxName);
				}
				return;
			}
			closeImageMenu();
			var lbCopy = e.target.closest?.("[data-pr-lightbox-copy]");
			if (lbCopy) {
				var box = document.getElementById("pr-lightbox");
				var lbImg = box ? box.querySelector(".pr-lightbox-img") : null;
				if (lbImg && lbImg.getAttribute("src")) {
					copyImageToClipboard(lbImg.getAttribute("src"), lbImg);
				}
				return;
			}
			var zoomTrigger = e.target.closest?.("[data-lightbox-src]");
			if (zoomTrigger) {
				var src = zoomTrigger.getAttribute("data-lightbox-src") || "";
				var name = zoomTrigger.querySelector("img")?.getAttribute("alt") || "";
				openLightbox(src, name);
				return;
			}
			var lb = document.getElementById("pr-lightbox");
			if (lb && !lb.hidden && (e.target === lb || e.target.closest?.(".pr-lightbox-close"))) {
				closeLightbox();
				return;
			}
			var attRemove = e.target.closest?.("[data-pr-att-remove]");
			if (attRemove) {
				var idx = attRemove.getAttribute("data-pr-att-remove");
				var field = attachmentInput();
				if (field && field.files && field.files.length && typeof DataTransfer !== "undefined") {
					var dt = new DataTransfer();
					Array.from(field.files).forEach((f, i) => {
						if (String(i) !== String(idx)) dt.items.add(f);
					});
					field.files = dt.files;
					if (!dt.files.length) field.value = "";
				}
				window.Shiny?.setInputValue("pr_attachment_remove", idx, {
					priority: "event",
				});
				window.PiRustAgent?.syncComposeUi?.();
				return;
			}
			var qRemove = e.target.closest?.("[data-pr-queue-remove]");
			if (qRemove) {
				window.Shiny?.setInputValue(
					"pr_queue_remove",
					qRemove.getAttribute("data-pr-queue-remove"),
					{ priority: "event" },
				);
			}
		});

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
