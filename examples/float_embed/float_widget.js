(function () {
	"use strict";

	let anchor = null;
	let drag = null;
	let suppressClickUntil = 0;

	const getBtn = () => document.getElementById("pr_float_btn");
	const getOverlay = () => document.getElementById("pr_float_overlay");
	const getMount = () => document.getElementById("pr_float_mount");

	// 将浮窗中的 .pr-root 放回原注释锚点，完整保留会话、草稿与 Shiny 绑定。
	function close() {
		const overlay = getOverlay();
		const mount = getMount();
		if (!overlay || !mount) return;
		const root = mount.querySelector(":scope > .pr-root");
		if (root && anchor) {
			anchor.replaceWith(root);
			anchor = null;
		}
		overlay.hidden = true;
		document.dispatchEvent(new CustomEvent("pr-float:close"));
		window.dispatchEvent(new Event("resize"));
	}

	// 将宿主页面里的同一棵 .pr-root 节点移入浮窗容器，不创建第二套状态。
	function open() {
		const btn = getBtn();
		const overlay = getOverlay();
		const mount = getMount();
		if (!overlay || !mount) return;
		if (mount.querySelector(":scope > .pr-root")) {
			overlay.hidden = false;
			return;
		}
		const selector = btn?.dataset.prFloatSource || ".pr-root";
		const root = document.querySelector(selector);
		if (!root) return;
		document.dispatchEvent(new CustomEvent("pr-float:before-open", { detail: { root } }));
		anchor = document.createComment("pr-float-root-anchor");
		root.replaceWith(anchor);
		mount.appendChild(root);
		overlay.hidden = false;
		window.dispatchEvent(new Event("resize"));
		root.querySelector("#pr_chat_draft")?.focus();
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
		if (event.target.closest("#pr_float_close") || event.target === overlay) {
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

	// 悬浮圆钮支持指针拖动，拖动结束后短时间抑制 click，避免误触打开。
	document.addEventListener("pointerdown", (event) => {
		const button = event.target.closest("#pr_float_btn");
		if (!button || event.button !== 0) return;
		const rect = button.getBoundingClientRect();
		drag = { button, x: event.clientX, y: event.clientY, left: rect.left, top: rect.top, moved: false };
		button.setPointerCapture(event.pointerId);
	});

	document.addEventListener("pointermove", (event) => {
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
		if (drag?.moved) suppressClickUntil = Date.now() + 350;
		drag = null;
	});

	window.PrFloatWidget = { open, close };
})();
