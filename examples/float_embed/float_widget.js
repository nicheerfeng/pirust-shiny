(function () {
	"use strict";

	let anchor = null;
	let drag = null;
	let winDrag = null;
	let hasPositioned = false;
	let suppressClickUntil = 0;

	const getBtn = () => document.getElementById("pr_float_btn");
	const getOverlay = () => document.getElementById("pr_float_overlay");
	const getMount = () => document.getElementById("pr_float_mount");
	const getDialog = () => getOverlay()?.querySelector(".pr-float-dialog");
	const isMobile = () => window.matchMedia("(max-width: 720px)").matches;

	// 将浮窗位置钳制在可视区域内，确保标题栏始终可抓回。
	function clampDialogPosition(dialog, left, top) {
		const w = dialog.offsetWidth || 480;
		const h = dialog.offsetHeight || 360;
		const minLeft = Math.min(8, Math.max(8, window.innerWidth - 120));
		const maxLeft = Math.max(8, window.innerWidth - Math.min(w, window.innerWidth) + Math.max(0, w - 120));
		const maxTop = Math.max(8, window.innerHeight - Math.min(h, 48));
		const clampedLeft = Math.max(Math.min(0, -w + 120), Math.min(window.innerWidth - 120, left));
		const clampedTop = Math.max(8, Math.min(maxTop, top));
		void minLeft; void maxLeft;
		dialog.style.left = `${Math.round(clampedLeft)}px`;
		dialog.style.top = `${Math.round(clampedTop)}px`;
	}

	// 桌面端首次打开居中放置；同一会话内再次打开保留用户上次拖拽/缩放状态。
	function ensureDialogPosition() {
		const dialog = getDialog();
		if (!dialog || isMobile()) return;
		if (!hasPositioned) {
			const rect = dialog.getBoundingClientRect();
			const left = Math.max(8, (window.innerWidth - rect.width) / 2);
			const top = Math.max(8, (window.innerHeight - rect.height) / 2);
			clampDialogPosition(dialog, left, top);
			hasPositioned = true;
		} else {
			clampDialogPosition(dialog, parseFloat(dialog.style.left) || 8, parseFloat(dialog.style.top) || 8);
		}
	}

	// 通过视口原子事务执行 DOM 搬家，统一保护浮球/×/Esc/展开全部入口。
	function runPreservingViewport(fn) {
		if (typeof window.PiRustAgent?.preserveViewport === "function") {
			return window.PiRustAgent.preserveViewport(fn);
		}
		return fn();
	}

	// 将浮窗中的 .pr-root 放回原注释锚点，完整保留会话、视口位置、草稿与 Shiny 绑定。
	function close() {
		const overlay = getOverlay();
		const mount = getMount();
		if (!overlay || !mount) return;
		runPreservingViewport(() => {
			const root = mount.querySelector(":scope > .pr-root");
			if (root && anchor) {
				anchor.replaceWith(root);
				anchor = null;
			}
			overlay.hidden = true;
			document.dispatchEvent(new CustomEvent("pr-float:close"));
			window.PiRustAgent?.syncSidebarLayout?.();
		});
		window.dispatchEvent(new Event("resize"));
	}

	// 将宿主页面里的同一棵 .pr-root 节点移入浮窗容器，不创建第二套状态。
	function open() {
		const btn = getBtn();
		const overlay = getOverlay();
		const mount = getMount();
		if (!overlay || !mount) return;
		if (mount.querySelector(":scope > .pr-root")) {
			runPreservingViewport(() => {
				overlay.hidden = false;
				ensureDialogPosition();
				window.PiRustAgent?.syncSidebarLayout?.();
				requestAnimationFrame(() => window.PiRustAgent?.syncSidebarLayout?.());
			});
			return;
		}
		const selector = btn?.dataset.prFloatSource || ".pr-root";
		const root = document.querySelector(selector);
		if (!root) return;
		runPreservingViewport(() => {
			document.dispatchEvent(new CustomEvent("pr-float:before-open", { detail: { root } }));
			anchor = document.createComment("pr-float-root-anchor");
			root.replaceWith(anchor);
			mount.appendChild(root);
			overlay.hidden = false;
			ensureDialogPosition();
			window.PiRustAgent?.syncSidebarLayout?.();
			requestAnimationFrame(() => window.PiRustAgent?.syncSidebarLayout?.());
		});
		window.dispatchEvent(new Event("resize"));
		root.querySelector("#pr_chat_draft")?.focus({ preventScroll: true });
	}

	document.addEventListener("click", (event) => {
		const overlay = getOverlay();
		if (!overlay) return;
		if (event.target.closest("#pr_float_btn")) {
			if (Date.now() < suppressClickUntil) return;
			if (overlay.hidden) {
				open();
				if (window.Shiny?.setInputValue) {
					window.Shiny.setInputValue("pr_float_open", Date.now(), { priority: "event" });
				}
			} else {
				close();
			}
			return;
		}
		if (event.target.closest("#pr_float_close")) {
			close();
			return;
		}
		if (event.target.closest("#pr_float_expand")) {
			const expandEvent = getBtn()?.dataset.prFloatExpandEvent || "pr_float_expand";
			close();
			document.dispatchEvent(new CustomEvent("pr-float:expand"));
			if (window.Shiny?.setInputValue) {
				window.Shiny.setInputValue(expandEvent, Date.now(), { priority: "event" });
			}
		}
	});

	document.addEventListener("keydown", (event) => {
		const overlay = getOverlay();
		if (event.key === "Escape" && overlay && !overlay.hidden) close();
	});

	// 标题栏支持拖拽窗口到屏幕任意位置（忽略按钮区域；手机端禁用）。
	document.addEventListener("pointerdown", (event) => {
		if (event.button !== 0 || isMobile()) return;
		const header = event.target.closest(".pr-float-header");
		if (header && !event.target.closest("button, a, input, select, textarea")) {
			const dialog = header.closest(".pr-float-dialog");
			if (!dialog) return;
			const rect = dialog.getBoundingClientRect();
			hasPositioned = true;
			winDrag = { dialog, x: event.clientX, y: event.clientY, left: rect.left, top: rect.top };
			header.setPointerCapture(event.pointerId);
			event.preventDefault();
			return;
		}
		const button = event.target.closest("#pr_float_btn");
		if (!button) return;
		const rect = button.getBoundingClientRect();
		drag = { button, x: event.clientX, y: event.clientY, left: rect.left, top: rect.top, moved: false };
		button.setPointerCapture(event.pointerId);
	});

	document.addEventListener("pointermove", (event) => {
		if (winDrag) {
			clampDialogPosition(
				winDrag.dialog,
				winDrag.left + (event.clientX - winDrag.x),
				winDrag.top + (event.clientY - winDrag.y),
			);
			return;
		}
		if (!drag) return;
		const dx = event.clientX - drag.x;
		const dy = event.clientY - drag.y;
		if (Math.abs(dx) + Math.abs(dy) < 6 && !drag.moved) return;
		drag.moved = true;
		const maxLeft = Math.max(8, window.innerWidth - drag.button.offsetWidth - 8);
		const maxTop = Math.max(8, window.innerHeight - drag.button.offsetHeight - 8);
		Object.assign(drag.button.style, {
			right: "auto",
			bottom: "auto",
			left: `${Math.max(8, Math.min(maxLeft, drag.left + dx))}px`,
			top: `${Math.max(8, Math.min(maxTop, drag.top + dy))}px`,
		});
	});

	document.addEventListener("pointerup", () => {
		winDrag = null;
		if (drag?.moved) suppressClickUntil = Date.now() + 350;
		drag = null;
	});

	window.addEventListener("resize", () => {
		const overlay = getOverlay();
		if (overlay && !overlay.hidden && hasPositioned) ensureDialogPosition();
	});

	window.PrFloatWidget = { open, close };
})();
