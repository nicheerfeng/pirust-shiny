/**
 * Web Search Hub — 适配 Teague Life 云端 pi-rust (QuickJS) 的内置联网搜索扩展
 *
 * 能力来源:
 *   - anysearch:    主力搜索与正文提取 (JSON-RPC -> api.anysearch.com，需 ANYSEARCH_API_KEY)
 *   - baidu_search: 百度网页/学术搜索 (百度千帆 API，需 BAIDU_API_KEY)
 *   - multi_search: 无 Key 多引擎兜底 (Bing CN + INT RSS)
 *
 * 密钥统一由「设置 -> 扩展 -> Web Search」通过子进程环境变量注入，不读取本地硬编码路径。
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const ANYSEARCH_ENDPOINT = "https://api.anysearch.com/mcp";
const BAIDU_WEB_SEARCH_URL =
	"https://qianfan.baidubce.com/v2/ai_search/web_search";
const BAIDU_SCHOLAR_URL =
	"https://qianfan.baidubce.com/v2/tools/baidu_scholar/search";

const MULTI_SEARCH_UA =
	"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";

interface MultiSearchResult {
	title: string;
	url: string;
	snippet: string;
	source: string;
}

// 从子进程环境变量读取 AnySearch API Key。
function getAnySearchKey(): string {
	return String(process.env.ANYSEARCH_API_KEY || "").trim();
}

// 从子进程环境变量读取百度千帆 API Key。
function getBaiduKey(): string {
	return String(process.env.BAIDU_API_KEY || "").trim();
}

// 调用 AnySearch JSON-RPC 接口。
async function anysearchCall(
	toolName: string,
	args: Record<string, any>,
): Promise<string> {
	const apiKey = getAnySearchKey();
	if (!apiKey) {
		throw new Error("未配置 ANYSEARCH_API_KEY");
	}
	const headers: Record<string, string> = {
		"Content-Type": "application/json",
		Authorization: `Bearer ${apiKey}`,
	};

	const res = await fetch(ANYSEARCH_ENDPOINT, {
		method: "POST",
		headers,
		body: JSON.stringify({
			jsonrpc: "2.0",
			id: 1,
			method: "tools/call",
			params: { name: toolName, arguments: args },
		}),
		signal: AbortSignal.timeout(30000),
	});

	if (!res.ok) throw new Error(`AnySearch HTTP ${res.status}`);
	const data: any = await res.json();
	if (data.error) {
		throw new Error(data.error.message || JSON.stringify(data.error));
	}

	const content = data.result?.content || [];
	for (const item of content) {
		if (item.type === "text") return item.text;
	}
	return JSON.stringify(data.result, null, 2);
}

// 将 AnySearch 返回的 JSON 字符串格式化为易读 Markdown 列表。
function formatSearchResults(raw: string): string {
	try {
		const data = JSON.parse(raw);
		if (!data || !data.results) return raw;

		const lines: string[] = [];
		if (data.answer) lines.push(`摘要: ${data.answer}\n`);
		for (const r of data.results || []) {
			lines.push(`• [${r.title || r.name || "链接"}](${r.url || r.link})`);
			if (r.snippet || r.content) {
				lines.push(`  ${String(r.snippet || r.content).slice(0, 400)}`);
			}
			lines.push("");
		}
		return lines.join("\n").trim() || raw;
	} catch {
		return raw;
	}
}

// 清理 HTML 实体和标签。
function cleanText(text: string): string {
	return text
		.replace(/<[^>]+>/g, " ")
		.replace(/&amp;/g, "&")
		.replace(/&lt;/g, "<")
		.replace(/&gt;/g, ">")
		.replace(/&quot;/g, '"')
		.replace(/&#39;/g, "'")
		.replace(/&#x27;/g, "'")
		.replace(/&#x2F;/g, "/")
		.replace(/\s+/g, " ")
		.trim();
}

// 过滤导航、登录页等无效链接。
function keepLink(url: string, title: string): boolean {
	if (!url.startsWith("http://") && !url.startsWith("https://")) return false;
	if (title.length < 2) return false;
	const blockedFragments = [
		"bing.com/search?",
		"google.com/search?",
		"duckduckgo.com",
		"support.google.com",
	];
	for (const b of blockedFragments) {
		if (url.includes(b)) return false;
	}
	const blockedTitles = new Set([
		"help",
		"support",
		"settings",
		"privacy",
		"sign in",
		"sign up",
		"登录",
		"注册",
	]);
	return !blockedTitles.has(title.trim().toLowerCase());
}

// 解析 Bing RSS XML 为结构化结果列表。
function parseBingRss(xml: string, maxResults: number): MultiSearchResult[] {
	const results: MultiSearchResult[] = [];
	const itemRe =
		/<item>[\s\S]*?<title>(.*?)<\/title>[\s\S]*?<link>(.*?)<\/link>[\s\S]*?<description>(.*?)<\/description>[\s\S]*?<\/item>/gi;
	let match: RegExpExecArray | null;
	while ((match = itemRe.exec(xml)) !== null && results.length < maxResults) {
		const title = cleanText(match[1]);
		const url = cleanText(match[2]);
		const snippet = cleanText(match[3].replace(/<[^>]+>/g, " "));
		if (title && url && keepLink(url, title)) {
			results.push({ title, url, snippet, source: "bing" });
		}
	}
	return results;
}

// 按中文/国际模式抓取 Bing RSS 结果。
async function searchBing(
	query: string,
	mode: "cn" | "intl",
	maxResults: number,
): Promise<MultiSearchResult[]> {
	const url =
		mode === "cn"
			? `https://www.bing.com/search?q=${encodeURIComponent(query)}&format=rss&mkt=zh-CN`
			: `https://www.bing.com/search?q=${encodeURIComponent(query)}&format=rss&ensearch=1`;

	const res = await fetch(url, {
		headers: {
			"User-Agent": MULTI_SEARCH_UA,
			"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
		},
		signal: AbortSignal.timeout(15000),
	});
	if (!res.ok) throw new Error(`Bing ${mode} HTTP ${res.status}`);
	return parseBingRss(await res.text(), maxResults);
}

// 并发检索 Bing CN 与 INT 并去重格式化。
async function multiSearch(
	query: string,
	options?: { count?: number; zone?: string },
): Promise<string> {
	const max = Math.min(options?.count || 8, 50);
	const allResults: MultiSearchResult[] = [];
	const errors: string[] = [];

	const tasks: Promise<MultiSearchResult[]>[] =
		options?.zone === "cn"
			? [searchBing(query, "cn", max)]
			: options?.zone === "intl"
				? [searchBing(query, "intl", max)]
				: [searchBing(query, "cn", max), searchBing(query, "intl", max)];

	const results = await Promise.allSettled(tasks);
	for (const r of results) {
		if (r.status === "fulfilled") allResults.push(...r.value);
		else errors.push(r.reason?.message || String(r.reason));
	}

	if (allResults.length === 0) {
		throw new Error(
			"multi_search 无可用结果" +
				(errors.length ? ` (${errors.join("; ")})` : ""),
		);
	}

	const seen = new Set<string>();
	const unique = allResults.filter((r) => {
		const key = r.url.toLowerCase();
		if (seen.has(key)) return false;
		seen.add(key);
		return true;
	});

	const lines: string[] = [`Multi_Search 搜索结果: "${query}"\n`];
	for (const r of unique) {
		lines.push(`• [${r.title}](${r.url})`);
		if (r.snippet) lines.push(`  ${r.snippet.slice(0, 400)}`);
		lines.push("");
	}
	if (errors.length > 0) {
		lines.push(`提示: ${errors.join("；")}`);
	}

	return lines.join("\n").trim();
}

// 直连抓取目标网页并抽取纯文本正文（无 AnySearch Key 或调用失败时的兜底）。
async function directFetchExtract(
	url: string,
	maxChars: number,
): Promise<string> {
	const res = await fetch(url, {
		headers: { "User-Agent": MULTI_SEARCH_UA },
		redirect: "follow",
		signal: AbortSignal.timeout(15000),
	});
	if (!res.ok) throw new Error(`HTTP ${res.status}`);
	const html = await res.text();
	let text = html
		.replace(/<script[\s\S]*?<\/script>/gi, "")
		.replace(/<style[\s\S]*?<\/style>/gi, "")
		.replace(/<nav[\s\S]*?<\/nav>/gi, "")
		.replace(/<footer[\s\S]*?<\/footer>/gi, "")
		.replace(/<header[\s\S]*?<\/header>/gi, "")
		.replace(/<[^>]+>/g, " ")
		.replace(/&nbsp;/g, " ")
		.replace(/&amp;/g, "&")
		.replace(/&lt;/g, "<")
		.replace(/&gt;/g, ">")
		.replace(/&quot;/g, '"')
		.replace(/&#39;/g, "'")
		.replace(/\s+/g, " ")
		.trim();
	if (text.length > maxChars) {
		text = text.slice(0, maxChars) + "\n\n[内容已截断]";
	}
	return text;
}

// 向 pi-rust 注册 6 个联网搜索与网页抓取工具。
export default function (pi: ExtensionAPI) {
	// 1. web_search — 主力网络搜索（AnySearch，未配置 Key 或失败时自动降级 Bing RSS）
	pi.registerTool({
		name: "web_search",
		label: "Web Search",
		description:
			"搜索网页获取实时信息。支持通用搜索和垂直领域搜索(金融/学术/代码等)。配置 ANYSEARCH_API_KEY 时优先使用 AnySearch，否则自动使用 Bing RSS 兜底。",
		parameters: Type.Object({
			query: Type.String({ description: "搜索关键词" }),
			count: Type.Optional(
				Type.Number({ description: "返回结果数量 (默认10, 最大100)" }),
			),
			domain: Type.Optional(
				Type.String({
					description: "垂直领域: code/travel/finance/academic/health/geo 等",
				}),
			),
			sub_domain: Type.Optional(
				Type.String({
					description:
						"子领域路由key。垂直搜索时需先调 list_search_domains 获取",
				}),
			),
			freshness: Type.Optional(
				Type.String({ description: "时间范围: day/week/month/year" }),
			),
			zone: Type.Optional(
				Type.String({ description: "区域: cn (中国大陆) / intl (国际)" }),
			),
		}),
		async execute(_toolCallId, params: any) {
			if (!getAnySearchKey()) {
				try {
					const fallbackText = await multiSearch(params.query, {
						count: params.count,
						zone: params.zone,
					});
					return {
						content: [{ type: "text", text: fallbackText }],
						details: {},
					};
				} catch (e: any) {
					return {
						content: [
							{
								type: "text",
								text: `搜索失败: ${e.message}\n可尝试 baidu_academic_search 或在「设置 → 扩展 → Web Search」配置 ANYSEARCH_API_KEY。`,
							},
						],
						details: {},
					};
				}
			}

			const args: any = { query: params.query };
			if (params.count) {
				args.max_results = Math.min(Math.max(1, params.count), 100);
			}
			if (params.domain) args.domain = params.domain;
			if (params.sub_domain) args.sub_domain = params.sub_domain;
			if (params.freshness) args.freshness = params.freshness;
			if (params.zone) args.zone = params.zone;

			try {
				const raw = await anysearchCall("search", args);
				return {
					content: [{ type: "text", text: formatSearchResults(raw) }],
					details: {},
				};
			} catch (e: any) {
				try {
					const fallbackText = await multiSearch(params.query, {
						count: params.count,
						zone: params.zone,
					});
					return {
						content: [
							{
								type: "text",
								text: `[AnySearch 不可用，已自动切换 multi_search 兜底]\n\n${fallbackText}`,
							},
						],
						details: {},
					};
				} catch (e2: any) {
					return {
						content: [
							{
								type: "text",
								text: `AnySearch 搜索失败: ${e.message}\nmulti_search 兜底也失败: ${e2.message}\n\n请尝试 baidu_academic_search 或稍后重试。`,
							},
						],
						details: {},
					};
				}
			}
		},
	});

	// 2. web_fetch — 网页内容提取（优先 AnySearch extract，未配置 Key 或失败时直连抽取）
	pi.registerTool({
		name: "web_fetch",
		label: "Web Fetch",
		description:
			"抓取指定URL并提取正文内容。适用于阅读文章、文档、新闻等。",
		parameters: Type.Object({
			url: Type.String({ description: "目标URL" }),
			max_chars: Type.Optional(
				Type.Number({ description: "最大返回字符数 (默认50000)" }),
			),
		}),
		async execute(_toolCallId, params: { url: string; max_chars?: number }) {
			const maxChars = params.max_chars ?? 50000;
			if (getAnySearchKey()) {
				try {
					const raw = await anysearchCall("extract", { url: params.url });
					const text =
						raw.length > maxChars
							? raw.slice(0, maxChars) + "\n\n[内容已截断]"
							: raw;
					return {
						content: [{ type: "text", text: `来源: ${params.url}\n\n${text}` }],
						details: {},
					};
				} catch {
					// 失败时继续直连兜底
				}
			}
			try {
				const text = await directFetchExtract(params.url, maxChars);
				return {
					content: [
						{
							type: "text",
							text: `来源: ${params.url}\n(直连提取)\n\n${text}`,
						},
					],
					details: {},
				};
			} catch (e2: any) {
				return {
					content: [{ type: "text", text: `抓取失败: ${e2.message}` }],
					details: {},
				};
			}
		},
	});

	// 3. list_search_domains — 查看 AnySearch 垂直搜索领域
	pi.registerTool({
		name: "list_search_domains",
		label: "List Search Domains",
		description:
			"查看 AnySearch 支持的垂直搜索领域及其子领域、查询格式。在执行垂直搜索前调用此工具获取正确的 sub_domain。",
		parameters: Type.Object({
			domain: Type.Optional(
				Type.String({ description: "领域名称 (不指定则返回所有领域)" }),
			),
		}),
		async execute(_toolCallId, params: { domain?: string }) {
			try {
				const args: any = {};
				if (params.domain) args.domain = params.domain;
				const raw = await anysearchCall("list_domains", args);
				return { content: [{ type: "text", text: raw }], details: {} };
			} catch (e: any) {
				return {
					content: [{ type: "text", text: `获取领域列表失败: ${e.message}` }],
					details: {},
				};
			}
		},
	});

	// 4. baidu_academic_search — 百度网页搜索 + 百度学术搜索
	pi.registerTool({
		name: "baidu_academic_search",
		label: "Baidu Academic Search",
		description:
			"百度网页搜索 + 百度学术搜索。适用于中文资料、学术论文等中国站点的搜索。使用百度千帆 API。",
		parameters: Type.Object({
			query: Type.String({ description: "搜索关键词" }),
			search_type: Type.Optional(
				Type.String({
					description: "搜索类型: web (网页) / scholar (学术), 默认 web",
				}),
			),
			count: Type.Optional(
				Type.Number({ description: "返回结果数量 (默认10, 最大50)" }),
			),
			page: Type.Optional(
				Type.Number({ description: "学术搜索页码, 从1开始 (仅 scholar 类型)" }),
			),
			time_range: Type.Optional(
				Type.String({
					description: "时间范围, 格式如 '7d' / '30d' / 'year' (仅 web 类型)",
				}),
			),
			site: Type.Optional(
				Type.String({ description: "限定站点域名 (仅 web 类型)" }),
			),
		}),
		async execute(_toolCallId, params: any) {
			const baiduKey = getBaiduKey();
			if (!baiduKey) {
				return {
					content: [
						{
							type: "text",
							text: "未配置 BAIDU_API_KEY，请在「设置 → 扩展 → Web Search」填写百度千帆 API Key。",
						},
					],
					details: {},
				};
			}
			const headers: Record<string, string> = {
				Authorization: `Bearer ${baiduKey}`,
				"Content-Type": "application/json",
			};

			try {
				if (params.search_type === "scholar") {
					const scholarHeaders: Record<string, string> = {
						Authorization: `Bearer ${baiduKey}`,
						"X-Appbuilder-From": "openclaw",
					};
					const queryParams = new URLSearchParams({
						wd: params.query,
						pageNum: String(Math.max(0, (params.page || 1) - 1)),
						enable_abstract: "false",
					});
					const res = await fetch(`${BAIDU_SCHOLAR_URL}?${queryParams}`, {
						headers: scholarHeaders,
						signal: AbortSignal.timeout(20000),
					});
					if (!res.ok) throw new Error(`百度学术 HTTP ${res.status}`);
					const data: any = await res.json();
					const results = Array.isArray(data)
						? data
						: data.data || data.results || [];
					const limit = Math.min(params.count || 10, 50);
					const sliced = results.slice(0, limit);

					const lines: string[] = [`百度学术搜索结果: "${params.query}"\n`];
					for (const r of sliced) {
						const title = r.title || r.Title || "";
						const authors = r.authors || r.Authors || r.author || "";
						const source = r.source || r.Source || r.abstractSource || "";
						const year = r.year || r.Year || "";
						const link = r.link || r.Link || r.url || r.URL || "";
						lines.push(`• **${title}**`);
						if (authors) {
							lines.push(
								`  作者: ${Array.isArray(authors) ? authors.join(", ") : authors}`,
							);
						}
						if (source) {
							lines.push(`  来源: ${source} ${year ? `(${year})` : ""}`);
						}
						if (link) lines.push(`  链接: ${link}`);
						lines.push("");
					}
					return {
						content: [{ type: "text", text: lines.join("\n").trim() || "未找到结果" }],
						details: {},
					};
				}

				const body = {
					messages: [{ content: params.query, role: "user" as const }],
					edition: "standard",
					search_source: "baidu_search_v2",
					resource_type_filter: [
						{ type: "web", top_k: Math.min(params.count || 10, 50) },
					],
					search_filter: {} as any,
					search_recency_filter: params.time_range || "year",
					safe_search: false,
				};
				if (params.site) {
					body.search_filter = { match: { site: [params.site] } };
				}

				const res = await fetch(BAIDU_WEB_SEARCH_URL, {
					method: "POST",
					headers: { ...headers, "X-Appbuilder-From": "openclaw" },
					body: JSON.stringify(body),
					signal: AbortSignal.timeout(20000),
				});
				if (!res.ok) throw new Error(`百度搜索 HTTP ${res.status}`);
				const data: any = await res.json();
				if (data.code) throw new Error(data.message || JSON.stringify(data));

				const refs = data.references || [];
				const lines: string[] = [`百度网页搜索结果: "${params.query}"\n`];
				for (const r of refs) {
					const title = r.title || "";
					const url = r.url || r.link || "";
					const snippet = r.snippet || r.abstract || "";
					lines.push(`• [${title}](${url})`);
					if (snippet) lines.push(`  ${snippet.slice(0, 400)}`);
					lines.push("");
				}
				return {
					content: [
						{ type: "text", text: lines.join("\n").trim() || "未找到结果" },
					],
					details: {},
				};
			} catch (e: any) {
				return {
					content: [{ type: "text", text: `百度搜索失败: ${e.message}` }],
					details: {},
				};
			}
		},
	});

	// 5. batch_search — 多关键词并行搜索（无 AnySearch Key 时自动并行走 Bing RSS）
	pi.registerTool({
		name: "batch_search",
		label: "Batch Search",
		description: "同时搜索多个关键词 (最多5个)，并行执行。适用于多意图查询。",
		parameters: Type.Object({
			queries: Type.Array(Type.String({ description: "搜索关键词" }), {
				description: "1-5个搜索关键词",
				minItems: 1,
				maxItems: 5,
			}),
			count: Type.Optional(
				Type.Number({ description: "每个查询返回结果数量 (默认5)" }),
			),
		}),
		async execute(_toolCallId, params: { queries: string[]; count?: number }) {
			if (params.queries.length < 1 || params.queries.length > 5) {
				return {
					content: [{ type: "text", text: "batch_search 支持 1-5 个查询" }],
					details: {},
				};
			}
			const count = params.count ?? 5;
			if (getAnySearchKey()) {
				try {
					const queries = params.queries.map((q) => ({
						query: q,
						max_results: Math.min(count, 20),
					}));
					const raw = await anysearchCall("batch_search", { queries });
					try {
						const data = JSON.parse(raw);
						const results = data.results || data;
						const lines: string[] = [];
						if (Array.isArray(results)) {
							for (const batch of results) {
								const q = batch.query || "";
								lines.push(`## "${q}"`);
								for (const r of batch.results || []) {
									lines.push(`• [${r.title || r.name}](${r.url || r.link})`);
									if (r.snippet || r.content) {
										lines.push(`  ${String(r.snippet || r.content).slice(0, 300)}`);
									}
								}
								lines.push("");
							}
						}
						return {
							content: [{ type: "text", text: lines.join("\n").trim() || raw }],
							details: {},
						};
					} catch {
						return { content: [{ type: "text", text: raw }], details: {} };
					}
				} catch {
					// AnySearch 不可用时回退并行 multi_search
				}
			}

			const settled = await Promise.allSettled(
				params.queries.map((q) => multiSearch(q, { count })),
			);
			const blocks = params.queries.map((q, idx) => {
				const item = settled[idx];
				if (item.status === "fulfilled") return `## "${q}"\n${item.value}`;
				return `## "${q}"\n搜索失败: ${item.reason?.message || String(item.reason)}`;
			});
			return {
				content: [{ type: "text", text: blocks.join("\n\n") }],
				details: {},
			};
		},
	});

	// 6. multi_search — 无 Key 多引擎兜底搜索
	pi.registerTool({
		name: "multi_search",
		label: "Multi Search (Fallback)",
		description:
			"无API Key的兜底搜索，基于 Bing RSS 引擎 (CN + INT)，当主力搜索不可用时使用。适用于通用网页搜索。",
		parameters: Type.Object({
			query: Type.String({ description: "搜索关键词" }),
			count: Type.Optional(
				Type.Number({ description: "返回结果数量 (默认8, 最大50)" }),
			),
			zone: Type.Optional(
				Type.String({
					description: "区域: cn (偏向中文) / intl (偏向国际), 默认两者并行",
				}),
			),
		}),
		async execute(_toolCallId, params: any) {
			try {
				const text = await multiSearch(params.query, {
					count: params.count,
					zone: params.zone,
				});
				return { content: [{ type: "text", text }], details: {} };
			} catch (e: any) {
				return {
					content: [{ type: "text", text: `multi_search 失败: ${e.message}` }],
					details: {},
				};
			}
		},
	});
}
