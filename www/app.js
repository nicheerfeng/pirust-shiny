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
			var text = String(msg?.text || "");
			if (!text) return;
			// 非 HTTPS 部署环境（如内网/IP HTTP）下 navigator.clipboard 可能不可用，降级走 execCommand。
			var fallback = () => {
				try {
					var ta = document.createElement("textarea");
					ta.value = text;
					ta.setAttribute("readonly", "readonly");
					ta.style.position = "fixed";
					ta.style.opacity = "0";
					document.body.appendChild(ta);
					ta.select();
					document.execCommand("copy");
					document.body.removeChild(ta);
				} catch (_) {}
			};
			if (navigator.clipboard?.writeText) {
				navigator.clipboard.writeText(text).catch(fallback);
			} else {
				fallback();
			}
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

		// 移除 bslib input_submit_textarea 自带提交绑定，统一由 PiRustAgent.submitDraft 负责发送与回执清框。
		function detachBslibSubmitBinding() {
			if (!window.jQuery) return;
			window.jQuery("#pr_chat_draft, #pr_chat_compose_action").off(".textSubmitInputBinding");
		}
		detachBslibSubmitBinding();
		if (window.jQuery) {
			window.jQuery(document).on("shiny:bound.prDraftGuard", (ev) => {
				if (ev?.target?.id === "pr_chat_draft" || ev?.target?.querySelector?.("#pr_chat_draft")) {
					detachBslibSubmitBinding();
				}
			});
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
					var comp = document.getElementById("pr-workbench-completions");
					if (comp && !comp.hidden) return;
					e.preventDefault();
					e.stopPropagation();
					submitDraft();
				}
			},
			true,
		);

		document.addEventListener(
			"click",
			(e) => {
				var btn = e.target.closest?.("#pr_chat_compose_action");
				if (!btn) return;
				if (btn.dataset.generating === "1") return;
				e.preventDefault();
				e.stopPropagation();
				submitDraft();
			},
			true,
		);

		// ── 侧栏线程交互：220ms 单击防抖选定、双击/F2 行内重命名、右键菜单 ──────
		var threadSelectTimer = null;
		var activeRenameState = null;

		function clearThreadSelectTimer() {
			if (threadSelectTimer) {
				clearTimeout(threadSelectTimer);
				threadSelectTimer = null;
			}
		}

		function startInlineRename(target) {
			var row = target?.classList?.contains("thread-row")
				? target
				: target?.closest?.(".thread-row");
			if (!row) return;
			var sid = row.getAttribute("data-sid") || "";
			if (!sid || sid.startsWith("draft:")) return;
			var label = row.querySelector(".thread-title-text");
			if (!label || row.querySelector(".thread-rename-input")) return;
			var original = label.textContent || row.getAttribute("data-title") || "";
			var field = document.createElement("input");
			field.type = "text";
			field.className = "thread-rename-input";
			field.value = original;
			field.maxLength = 100;
			activeRenameState = { sid: sid, original: original, draft: original };
			label.replaceWith(field);
			field.focus();
			field.select();
			var done = false;
			function finish(commit) {
				if (done) return;
				done = true;
				activeRenameState = null;
				var value = (field.value || "").trim();
				var span = document.createElement("span");
				span.className = "thread-title-text";
				span.textContent = commit && value ? value : original;
				if (field.isConnected) field.replaceWith(span);
				if (commit && value && value !== original) {
					window.Shiny.setInputValue(
						"pr_thread_rename",
						{ sid: sid, value: value },
						{ priority: "event" },
					);
				}
			}
			field.addEventListener("input", () => {
				if (activeRenameState && activeRenameState.sid === sid) {
					activeRenameState.draft = field.value;
				}
			});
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
			field.addEventListener("dblclick", (event) => {
				event.stopPropagation();
			});
		}

		// 消息区交互：复制（1.6s 对勾）、终轮回撤编辑、按消息分叉、Escape 关闭弹层
		document.addEventListener(
			"click",
			(e) => {
				if (!e.target.closest?.(".pr-root")) return;
				var copyBtn = e.target.closest?.(".nb-msg-copy[data-chat-copy]");
				if (copyBtn) {
					e.preventDefault();
					e.stopPropagation();
					var txt = copyBtn.getAttribute("data-chat-copy") || "";
					if (txt && navigator.clipboard?.writeText) {
						navigator.clipboard.writeText(txt).catch(() => {});
					}
					copyBtn.classList.add("is-copied");
					setTimeout(() => copyBtn.classList.remove("is-copied"), 1600);
					return;
				}
				var rollbackBtn = e.target.closest?.("[data-chat-rollback]");
				if (rollbackBtn) {
					e.preventDefault();
					e.stopPropagation();
					var entryId = rollbackBtn.getAttribute("data-entry-id") || "";
					window.Shiny.setInputValue(
						"pr_turn_rollback",
						{ entry_id: entryId, nonce: Date.now() },
						{ priority: "event" },
					);
					return;
				}
				var skillPill = e.target.closest?.(".nb-skill-pill[data-skill-path]");
				if (skillPill) {
					e.preventDefault();
					e.stopPropagation();
					var sPath = skillPill.getAttribute("data-skill-path") || "";
					var sName = skillPill.getAttribute("data-skill-name") || "";
					if (sPath) {
						window.Shiny.setInputValue(
							"pr_skill_open",
							{ path: sPath, name: sName, ts: Date.now() },
							{ priority: "event" },
						);
					}
					return;
				}
				var docCopyBtn = e.target.closest?.("[data-skill-doc-copy]");
				if (docCopyBtn) {
					e.preventDefault();
					e.stopPropagation();
					var dPath = docCopyBtn.getAttribute("data-skill-doc-copy") || "";
					if (dPath && navigator.clipboard?.writeText) {
						navigator.clipboard.writeText(dPath).catch(() => {});
					}
					window.Shiny.setInputValue("pr_ft_copied", dPath, { priority: "event" });
					return;
				}
				var forkBtn = e.target.closest?.("[data-chat-fork]");
				if (forkBtn) {
					e.preventDefault();
					e.stopPropagation();
					var fEntryId = forkBtn.getAttribute("data-chat-fork") || "";
					var fRole = forkBtn.getAttribute("data-msg-role") || "assistant";
					if (!fEntryId) return;
					window.Shiny.setInputValue(
						"pr_msg_fork",
						{ entry_id: fEntryId, role: fRole, nonce: Date.now() },
						{ priority: "event" },
					);
					return;
				}
			},
			false,
		);

		window.PiRustAgent = {
			...(window.PiRustAgent || {}),
			startInlineRename: startInlineRename,
		};

		// 保护正在重命名的输入框不被侧栏重渲染瞬间打断
		if (window.jQuery) {
			window.jQuery(document).on("shiny:value", (event) => {
				if (event.target?.id === "pr_sidebar_threads" && activeRenameState) {
					var snapshot = { ...activeRenameState };
					requestAnimationFrame(() => {
						var row = document.querySelector(
							`#pr_sidebar_threads .thread-row[data-sid="${CSS.escape(snapshot.sid)}"]`,
						);
						if (!row || row.querySelector(".thread-rename-input")) return;
						startInlineRename(row);
						var input = row.querySelector(".thread-rename-input");
						if (input) {
							input.value = snapshot.draft;
							input.focus();
						}
					});
				}
			});
		}

		// 右键菜单与确认弹窗状态
		var ctxMenu = () => document.getElementById("pr-thread-context-menu");
		var ctxTargetSid = "";
		var ctxTargetTitle = "";

		function hideThreadContextMenu() {
			var menu = ctxMenu();
			if (menu) {
				menu.hidden = true;
				menu.removeAttribute("data-target-sid");
			}
		}

		function showThreadContextMenu(row, clientX, clientY) {
			var menu = ctxMenu();
			if (!menu || !row) return;
			var sid = row.getAttribute("data-sid") || "";
			if (!sid) return;
			var archived = row.getAttribute("data-archived") === "1";
			var running = row.getAttribute("data-running") === "1";
			var isDraft = sid.startsWith("draft:");
			ctxTargetSid = sid;
			ctxTargetTitle =
				row.getAttribute("data-title") ||
				row.querySelector(".thread-title-text")?.textContent ||
				"该会话";

			menu.querySelectorAll("[data-ctx-scope]").forEach((el) => {
				var scope = el.getAttribute("data-ctx-scope");
				var show =
					scope === "both" ||
					(archived && scope === "archived") ||
					(!archived && scope === "active");
				el.hidden = !show;
				var op = el.getAttribute("data-pr-thread-ctx-op");
				if (op === "rename") {
					el.disabled = isDraft;
				} else if (op === "fork" || op === "archive" || op === "delete") {
					el.disabled = isDraft || running;
				} else if (op === "export" || op === "export_json" || op === "unarchive") {
					el.disabled = isDraft;
				}
			});
			// 同步分隔线可见性：避免连续出现或首尾出现分隔线
			menu.querySelectorAll(".pr-ctx-sep").forEach((sep) => {
				sep.hidden = false;
			});

			menu.setAttribute("data-target-sid", sid);
			menu.hidden = false;
			var rect = menu.getBoundingClientRect();
			var x = Math.min(clientX, Math.max(8, window.innerWidth - rect.width - 10));
			var y = Math.min(clientY, Math.max(8, window.innerHeight - rect.height - 10));
			menu.style.left = `${x}px`;
			menu.style.top = `${y}px`;
		}

		var confirmActionCb = null;
		function openConfirmModal({ title, desc, confirmText, onConfirm }) {
			var modal = document.getElementById("pr-confirm-modal");
			if (!modal) return;
			var tEl = document.getElementById("pr-confirm-title");
			var dEl = document.getElementById("pr-confirm-desc");
			var okBtn = document.getElementById("pr-confirm-ok");
			if (tEl) tEl.textContent = title || "确认操作";
			if (dEl) dEl.textContent = desc || "";
			if (okBtn) okBtn.textContent = confirmText || "确认";
			confirmActionCb = onConfirm || null;
			modal.hidden = false;
			okBtn?.focus();
		}

		function closeConfirmModal() {
			var modal = document.getElementById("pr-confirm-modal");
			if (modal) modal.hidden = true;
			confirmActionCb = null;
		}

		// 单击防抖（220ms）选中会话
		document.addEventListener(
			"click",
			(e) => {
				if (!e.target.closest?.(".pr-root")) {
					hideThreadContextMenu();
					return;
				}
				if (e.target.closest?.("#pr-confirm-ok")) {
					var cb = confirmActionCb;
					closeConfirmModal();
					if (typeof cb === "function") cb();
					return;
				}
				if (e.target.closest?.("[data-pr-confirm-cancel]")) {
					closeConfirmModal();
					return;
				}
				var ctxBtn = e.target.closest?.("[data-pr-thread-ctx-op]");
				if (ctxBtn) {
					e.preventDefault();
					e.stopPropagation();
					var op = ctxBtn.getAttribute("data-pr-thread-ctx-op") || "";
					var sid = ctxTargetSid;
					var title = ctxTargetTitle;
					hideThreadContextMenu();
					if (!sid || ctxBtn.disabled) return;
					if (op === "rename") {
						var targetRow = document.querySelector(
							`#pr_sidebar_threads .thread-row[data-sid="${CSS.escape(sid)}"]`,
						);
						if (targetRow) startInlineRename(targetRow);
					} else if (op === "delete") {
						openConfirmModal({
							title: "确认彻底删除会话",
							desc: `将把「${title}」移入系统回收站，并从会话列表移除。此操作不可撤销。`,
							confirmText: "移入回收站",
							onConfirm: () => {
								window.Shiny.setInputValue(
									"pr_thread_action",
									{ sid: sid, action: "delete" },
									{ priority: "event" },
								);
							},
						});
					} else if (op) {
						window.Shiny.setInputValue(
							"pr_thread_action",
							{ sid: sid, action: op },
							{ priority: "event" },
						);
					}
					return;
				}
				if (!e.target.closest?.("#pr-thread-context-menu")) {
					hideThreadContextMenu();
				}

				if (e.target.closest?.(".thread-rename-input")) return;
				var mainEl = e.target.closest?.(".thread-main[data-thread-select]");
				if (mainEl) {
					if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
						return;
					}
					var sid = mainEl.getAttribute("data-thread-select") || "";
					if (!sid) return;
					clearThreadSelectTimer();
					threadSelectTimer = setTimeout(() => {
						threadSelectTimer = null;
						window.Shiny.setInputValue("pr_thread_select", sid, {
							priority: "event",
						});
					}, 220);
				}
			},
			false,
		);

		// 双击标题行内重命名（取消单击防抖）
		document.addEventListener(
			"dblclick",
			(e) => {
				var mainEl = e.target.closest?.(".thread-main[data-thread-select]");
				if (!mainEl || !e.target.closest?.(".pr-root")) return;
				if (e.target.closest?.(".thread-rename-input")) return;
				clearThreadSelectTimer();
				e.preventDefault();
				e.stopPropagation();
				startInlineRename(mainEl);
			},
			true,
		);

		// F2 快捷键重命名聚焦线程；Escape 关闭活跃弹层与菜单
		document.addEventListener(
			"keydown",
			(e) => {
				if (e.key === "Escape") {
					hideThreadContextMenu();
					closeConfirmModal();
					if (document.querySelector(".pr-root .skill-doc-panel.active")) {
						window.Shiny?.setInputValue("pr_skill_doc_close", Date.now(), {
							priority: "event",
						});
					} else if (document.querySelector(".pr-root .branch-panel.active")) {
						window.Shiny?.setInputValue("pr_branch_close", Date.now(), {
							priority: "event",
						});
					} else if (document.querySelector(".pr-root .picker-panel.active")) {
						window.Shiny?.setInputValue("pr_picker_close", Date.now(), {
							priority: "event",
						});
					} else if (document.querySelector(".pr-root .settings-panel.active")) {
						window.Shiny?.setInputValue("pr_cancel_settings", Date.now(), {
							priority: "event",
						});
					}
					return;
				}
				if (e.key === "F2") {
					var row = document.activeElement?.closest?.(".thread-row[data-sid]");
					if (row && !row.querySelector(".thread-rename-input")) {
						clearThreadSelectTimer();
						e.preventDefault();
						startInlineRename(row);
					}
				}
			},
			false,
		);

		// 右键菜单弹出
		document.addEventListener(
			"contextmenu",
			(e) => {
				var row = e.target.closest?.("#pr_sidebar_threads .thread-row[data-sid]");
				if (!row || e.target.closest?.(".thread-rename-input")) return;
				clearThreadSelectTimer();
				e.preventDefault();
				e.stopPropagation();
				showThreadContextMenu(row, e.clientX, e.clientY);
			},
			false,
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
			window.PiRustAgent.syncComposerHighlight?.();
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
