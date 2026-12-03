import type { BrowserTab } from "./types"

export const OPEN_IN_BROWSER_LABEL = "Open in your browser"

const BROWSER_KEYS = ["Enter", "Tab", "Escape", "Backspace", "Delete", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown", "Space"] as const
const MAX_SCROLL_DELTA = 4_000

export type BrowserControl =
  | { action: "click"; x: number; y: number }
  | { action: "scroll"; x: number; y: number; deltaX: number; deltaY: number }
  | { action: "type"; text: string }
  | { action: "key"; key: typeof BROWSER_KEYS[number] }
  | { action: "navigate"; url: string }
  | { action: "back" | "forward" | "reload" }

export function getBrowserKey(value: string) {
  const key = value === " " ? "Space" : value
  return BROWSER_KEYS.find(candidate => candidate === key)
}

export function browserScrollDelta(value: number) {
  return Math.max(-MAX_SCROLL_DELTA, Math.min(MAX_SCROLL_DELTA, Math.round(value)))
}

export type BrowserLibraryItem = {
  id: string
  title: string
  url: string
  favicon?: string
  detail?: string
}

export function parseUrl(value: string, base?: string) {
  try { return new URL(value, base) } catch { return undefined }
}

/** Short source label shared by Home and Browser tab cards. */
export function tabDomain(value: string) {
  const url = parseUrl(value)
  const host = url?.hostname.replace(/^www\./, "") ?? ""
  if (host === "slack.com" || host.endsWith(".slack.com")) return "SLACK"
  if (host.endsWith(".atlassian.net") && /\/(?:browse|jira)\//.test(url?.pathname ?? "")) return "JIRA"
  return host.toUpperCase() || "TAB"
}

export function getWebsiteUrl(value: string) {
  const url = parseUrl(value)
  if (!url) return
  if (url.protocol === "https:" || url.protocol === "http:") return url.href
}

/** Keeps tab metadata on a single line inside a quoted prompt or Markdown reference. */
export function escapeTabField(value: string) {
  return value.replace(/[\\"()[\]]/g, "\\$&").replace(/\r\n|[\r\n]/g, "\\n")
}

export function isTabResponse(value: unknown): value is { tabs: BrowserTab[] } {
  if (typeof value !== "object" || value === null) return false
  const tabs = Reflect.get(value, "tabs")
  return Array.isArray(tabs) && tabs.every((tab) => {
    if (typeof tab !== "object" || tab === null) return false
    const loaded = Reflect.get(tab, "loaded")
    const favicon = Reflect.get(tab, "favicon")
    const lastAccessed = Reflect.get(tab, "lastAccessed")
    return typeof Reflect.get(tab, "targetId") === "string"
      && typeof Reflect.get(tab, "url") === "string"
      && typeof Reflect.get(tab, "title") === "string"
      && typeof Reflect.get(tab, "active") === "boolean"
      && (loaded === null || typeof loaded === "boolean")
      && (favicon == null || typeof favicon === "string")
      && (lastAccessed == null || typeof lastAccessed === "number" && Number.isFinite(lastAccessed))
  })
}

export function getBrowserStreamUrl({ targetId, sessionId, isShowingAll = false, fps = 2 }: {
  targetId: string
  sessionId?: string
  isShowingAll?: boolean
  fps?: number
}) {
  const query = new URLSearchParams({ fps: String(fps) })
  if (sessionId) query.set("session", sessionId)
  if (isShowingAll) query.set("all", "true")
  return `/api/native/browser/tabs/${encodeURIComponent(targetId)}/stream.mjpeg?${query}`
}

export function parseBrowserLibrary(value: unknown, kind: "history" | "bookmarks"): BrowserLibraryItem[] {
  if (typeof value !== "object" || value === null || !Array.isArray(Reflect.get(value, "items"))) {
    throw new Error("Invalid browser library response.")
  }
  return Reflect.get(value, "items").flatMap((item: unknown) => {
    if (typeof item !== "object" || item === null) return []
    const url = Reflect.get(item, "url")
    if (typeof url !== "string" || !getWebsiteUrl(url)) return []
    const title = Reflect.get(item, "title")
    const id = Reflect.get(item, "id")
    const favicon = Reflect.get(item, "faviconUrl")
    const visitCount = Reflect.get(item, "visitCount")
    return [{
      id: typeof id === "string" ? id : `${kind}:${url}`,
      title: typeof title === "string" && title.trim() ? title : new URL(url).hostname,
      url,
      favicon: typeof favicon === "string" && favicon ? favicon : undefined,
      detail: kind === "history" && typeof visitCount === "number" && Number.isSafeInteger(visitCount) && visitCount >= 0 ? `${visitCount} visits` : undefined,
    }]
  })
}
