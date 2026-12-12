import * as stylex from "@stylexjs/stylex"
import {
  ArrowLeft,
  ArrowRight,
  Bookmark,
  CornerDownLeft,
  ExternalLink,
  Ellipsis,
  ChevronsUpDown,
  RotateCw,
  Focus,
  Globe2,
  History,
  Maximize2,
  PanelLeft,
  Search,
  Send,
  Trash2,
  X,
} from "lucide-react"
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react"
import { AnimatePresence } from "motion/react"
import { formatRequestError } from "./errors"

import { tokens } from "./tokens.stylex"
import { focusDialogSurface, styles as ui } from "./ui"
import { useIsPhone } from "./TabBar"
import { useAutoRefresh } from "./useAutoRefresh"
import type { BrowserTab, UseChat } from "./types"
import { escapeTabField, getWebsiteUrl, tabDomain, isTabResponse, OPEN_IN_BROWSER_LABEL, parseBrowserLibrary, type BrowserControl, type BrowserLibraryItem } from "./browser"
import { ImagePreview } from "./ImagePreview"
import { useBrowserInput } from "./useBrowserInput"
import { Button } from "./Button"
import { Dialog, DialogActions, DialogDescription } from "./Dialog"

const TAB_REFRESH_INTERVAL_MS = 2_000
const PREVIEW_REFRESH_INTERVAL_MS = 1_000
const THUMBNAIL_REFRESH_INTERVAL_MS = 10_000
const BROWSER_REQUEST_TIMEOUT_MS = 60_000
const ICON_SIZE = 20
const ICON_STROKE = 1.8

type BrowserPanelProps = {
  request: UseChat['request']
  notify: (message: string, kind?: "error" | "success") => void
  onCountChange?: (count: number) => void
  onDetailChange?: (isDetail: boolean) => void
  onStart: (prompt: string) => void
  onClose: () => void
  sessionId?: string
  initialTargetId?: string
  headerMeta?: React.ReactNode
}

type PreviewStatus = "idle" | "loading" | "ready" | "asleep" | "missing" | "error"

export function BrowserPanel({ request, notify, onStart, onClose, sessionId, initialTargetId, onCountChange, onDetailChange, headerMeta }: BrowserPanelProps) {
  const isPhone = useIsPhone()
  const [isShowingAllTabs, setShowingAllTabs] = useState(false)
  const sessionQuery = sessionId ? `&session=${encodeURIComponent(sessionId)}${isShowingAllTabs ? '&all=true' : ''}` : ""
  const initialTargetRef = useRef(initialTargetId)
  const [tabs, setTabs] = useState<BrowserTab[]>([])
  useEffect(() => { onCountChange?.(tabs.length) }, [tabs.length, onCountChange])
  const [selectedTab, setSelectedTab] = useState<BrowserTab>()
  useEffect(() => {
    onDetailChange?.(!!selectedTab)
    return () => onDetailChange?.(false)
  }, [selectedTab, onDetailChange])
  const [query, setQuery] = useState("")
  const [isLoadingTabs, setIsLoadingTabs] = useState(true)
  const [listError, setListError] = useState<string>()
  const [instruction, setInstruction] = useState("")
  const [isOpenFormVisible, setIsOpenFormVisible] = useState(false)
  const [newTabUrl, setNewTabUrl] = useState("")
  const [openingTabs, setOpeningTabs] = useState<{ id: string; url: string }[]>([])
  const closingTabsRef = useRef(new Set<string>())
  const [previewFrame, setPreviewFrame] = useState<{ targetId: string; url: string }>()
  const [previewStatus, setPreviewStatus] = useState<PreviewStatus>("idle")
  const [isPreviewExpanded, setPreviewExpanded] = useState(false)
  const [controlText, setControlText] = useState("")
  const [editingAddress, setEditingAddress] = useState(false)
  const [actionsOpen, setActionsOpen] = useState(false)
  const [typingInPage, setTypingInPage] = useState(false)
  const [address, setAddress] = useState("")
  const [listMode, setListMode] = useState<"tabs" | "history" | "bookmarks">("tabs")
  const [libraryItems, setLibraryItems] = useState<BrowserLibraryItem[]>([])
  const [libraryError, setLibraryError] = useState<string>()
  const [isLoadingLibrary, setLoadingLibrary] = useState(false)
  const [busyAction, setBusyAction] = useState<string>()
  const [isConfirmingClose, setIsConfirmingClose] = useState(false)
  const [closeCandidate, setCloseCandidate] = useState<BrowserTab>()
  const listGenerationRef = useRef(0)
  const captureGenerationRef = useRef(0)
  const previewUrlRef = useRef<string | undefined>(undefined)
  const panelRef = useRef<HTMLElement>(null)
  const controlAbortRef = useRef<AbortController | undefined>(undefined)
  const controlTailRef = useRef<Promise<boolean | void>>(Promise.resolve())
  const backButtonRef = useRef<HTMLButtonElement>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)
  const actionsButtonRef = useRef<HTMLButtonElement>(null)
  const cancelCloseRef = useRef<HTMLButtonElement>(null)
  const wasClosingRef = useRef(false)
  const selectedTargetRef = useRef<string | undefined>(undefined)
  const selectedTabId = selectedTab?.targetId
  const websiteUrl = selectedTab && getWebsiteUrl(selectedTab.url)
  const previewSource = previewFrame?.targetId === selectedTabId ? previewFrame?.url : undefined
  const isClosingTab = busyAction === "close"
  const isSelectedTabAsleep = selectedTab?.loaded === false
  const isSelectedTabMissing = !!selectedTabId && !tabs.some((tab) => tab.targetId === selectedTabId)
  const canControl = !!selectedTabId && !isSelectedTabAsleep && !isSelectedTabMissing

  useLayoutEffect(() => {
    const dialog = panelRef.current?.closest("dialog")
    if (dialog && document.activeElement === dialog) focusDialogSurface(dialog)
  }, [])

  useLayoutEffect(() => {
    if (selectedTab) {
      selectedTargetRef.current = selectedTab.targetId
      backButtonRef.current?.focus({ preventScroll: true })
    } else if (selectedTargetRef.current) {
      const buttons = [...panelRef.current?.querySelectorAll<HTMLButtonElement>("[data-browser-tab]") ?? []]
      const target = buttons.find((button) => button.dataset.browserTab === selectedTargetRef.current) ?? buttons[0] ?? searchInputRef.current
      target?.focus({ preventScroll: true })
      selectedTargetRef.current = undefined
    }
  }, [selectedTab?.targetId])

  useLayoutEffect(() => {
    if (wasClosingRef.current && !isClosingTab) actionsButtonRef.current?.focus({ preventScroll: true })
    wasClosingRef.current = isClosingTab
  }, [isClosingTab])

  const loadTabs = useCallback(async (signal?: AbortSignal) => {
    const generation = ++listGenerationRef.current
    setIsLoadingTabs(true)
    try {
      const response = await request(`/api/tabs?refresh=true${sessionQuery}`, { cache: "no-store", signal })
      const value: unknown = await response.json()
      if (signal?.aborted || generation !== listGenerationRef.current) return
      if (!isTabResponse(value)) throw new Error("Invalid tab list.")
      const seen = new Set(closingTabsRef.current)
      const sortedTabs = value.tabs.filter(tab => {
        if (seen.has(tab.targetId)) return false
        seen.add(tab.targetId)
        return true
      })
      setTabs(sortedTabs)
      const initialTarget = initialTargetRef.current
      setSelectedTab((current) => sortedTabs.find((tab) => tab.targetId === (current?.targetId ?? initialTarget)))
      if (sortedTabs.some((tab) => tab.targetId === initialTarget)) initialTargetRef.current = undefined
      setListError(undefined)
    } catch (error) {
      if (!signal?.aborted && generation === listGenerationRef.current) setListError(getErrorMessage(error))
    } finally {
      if (generation === listGenerationRef.current) setIsLoadingTabs(false)
    }
  }, [request, sessionQuery])

  useAutoRefresh(loadTabs, TAB_REFRESH_INTERVAL_MS)

  useEffect(() => {
    return () => {
      listGenerationRef.current += 1
    }
  }, [])

  const capturePreview = useCallback(async (signal: AbortSignal) => {
    if (!selectedTabId || isSelectedTabAsleep || isSelectedTabMissing) return
    const generation = ++captureGenerationRef.current
    if (!previewUrlRef.current) setPreviewStatus("loading")
    let nextUrl: string | undefined
    try {
      const response = await request(
        `/api/tabs/${encodeURIComponent(selectedTabId)}/shot?fresh=true${sessionQuery}`,
        { cache: "no-store", signal },
      )
      const blob = await response.blob()
      if (!blob.type.startsWith("image/")) throw new Error("The preview was not an image.")
      nextUrl = URL.createObjectURL(blob)
      const image = new Image()
      image.src = nextUrl
      await image.decode()
      if (signal.aborted || generation !== captureGenerationRef.current) return
      const previousUrl = previewUrlRef.current
      previewUrlRef.current = nextUrl
      setPreviewFrame({ targetId: selectedTabId, url: nextUrl })
      nextUrl = undefined
      setPreviewStatus("ready")
      if (previousUrl) URL.revokeObjectURL(previousUrl)
    } catch (error) {
      if (signal.aborted || generation !== captureGenerationRef.current) return
      const status = getErrorStatus(error)
      setPreviewStatus(status === 409 ? "asleep" : status === 404 ? "missing" : "error")
    } finally {
      if (nextUrl) URL.revokeObjectURL(nextUrl)
    }
  }, [request, selectedTabId, isSelectedTabAsleep, isSelectedTabMissing, sessionQuery])

  useEffect(() => {
    captureGenerationRef.current += 1
    if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
    previewUrlRef.current = undefined
    setPreviewFrame(undefined)
    setBusyAction(undefined)
    setPreviewExpanded(false)
    setControlText("")
    setAddress(selectedTab?.url ?? "")
    setEditingAddress(false)
    setActionsOpen(false)
    setTypingInPage(false)
    setInstruction("")
    setIsConfirmingClose(false)
    setPreviewStatus("idle")
    return () => { captureGenerationRef.current += 1 }
  }, [selectedTabId])

  useAutoRefresh(capturePreview, PREVIEW_REFRESH_INTERVAL_MS, !!selectedTabId && !isSelectedTabAsleep && !isSelectedTabMissing && !isClosingTab)

  useEffect(() => {
    return () => {
      if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
    }
  }, [])

  useEffect(() => {
    if (listMode === "tabs") return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      setLoadingLibrary(true)
      const params = new URLSearchParams({ kind: listMode, query: query.trim() })
      if (sessionId) params.set("session", sessionId)
      void request(`/api/native/browser/library?${params}`, { cache: "no-store", signal: controller.signal })
        .then(response => response.json())
        .then((value: unknown) => {
          if (controller.signal.aborted) return
          setLibraryItems(parseBrowserLibrary(value, listMode))
          setLibraryError(undefined)
        })
        .catch(error => {
          if (!controller.signal.aborted) setLibraryError(getErrorMessage(error))
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoadingLibrary(false)
        })
    }, 200)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [listMode, query, request, sessionId])

  /** Open a tab within the currently selected chat scope. */
  const requestTab = (url: string) => request(`/api/tabs?${sessionQuery.slice(1)}`, {
    method: "POST",
    body: JSON.stringify({ url }),
  })

  const runTabAction = async (action: "focus" | "open" | "close", tabToClose?: BrowserTab) => {
    const target = tabToClose ?? selectedTab
    if (!target || busyAction || closingTabsRef.current.has(target.targetId)) return
    if (action !== "close") setBusyAction(action)
    if (action === "close") {
      closingTabsRef.current.add(target.targetId)
      listGenerationRef.current += 1
      setTabs(current => current.filter(tab => tab.targetId !== target.targetId))
      setSelectedTab(current => current?.targetId === target.targetId ? undefined : current)
      setIsConfirmingClose(false)
    }
    try {
      if (action === "focus") {
        await request(`/api/tabs/${encodeURIComponent(target.targetId)}/focus?${sessionQuery.slice(1)}`, { method: "POST" })
        notify("Focus request sent.", "success")
      } else if (action === "open") {
        await requestTab(target.url)
        notify("Opened a new copy of the tab.", "success")
        await loadTabs()
      } else {
        try {
          await request(`/api/tabs/${encodeURIComponent(target.targetId)}?all=true${sessionId ? `&session=${encodeURIComponent(sessionId)}` : ""}`, { method: "DELETE", signal: AbortSignal.timeout(BROWSER_REQUEST_TIMEOUT_MS) })
        } catch (error) {
          if (getErrorStatus(error) !== 404) throw error
        }
        notify("Tab closed.", "success")
      }
    } catch (error) {
      if (action === "close") {
        setTabs(current => [...current.filter(tab => tab.targetId !== target.targetId), target])
        if (!tabToClose) setSelectedTab(current => current ?? target)
      }
      const status = getErrorStatus(error)
      if (status === 404) setPreviewStatus("missing")
      else if (status === 409) setPreviewStatus("asleep")
      notify(getErrorMessage(error), "error")
    } finally {
      closingTabsRef.current.delete(target.targetId)
      if (action !== "close") setBusyAction(undefined)
      if (action === "close") void loadTabs()
    }
  }

  useEffect(() => {
    const controller = new AbortController()
    controlAbortRef.current = controller
    controlTailRef.current = Promise.resolve()
    return () => controller.abort()
  }, [selectedTabId, sessionQuery])

  const sendControl = useCallback((payload: BrowserControl): Promise<boolean> => {
    const controller = controlAbortRef.current
    if (!selectedTabId || !canControl || !controller || controller.signal.aborted) return Promise.resolve(false)
    const send = async () => {
      if (controller.signal.aborted) return false
      setBusyAction(payload.action)
      try {
        const response = await request(
          `/api/native/browser/tabs/${encodeURIComponent(selectedTabId)}/control?${sessionQuery.slice(1)}`,
          { method: "POST", body: JSON.stringify(payload), signal: AbortSignal.any([controller.signal, AbortSignal.timeout(BROWSER_REQUEST_TIMEOUT_MS)]) },
        )
        const value: unknown = await response.json()
        if (controller.signal.aborted) return false
        if (typeof value !== "object" || value === null) throw new Error("Invalid browser response.")
        const nextUrl = Reflect.get(value, "url")
        const nextTitle = Reflect.get(value, "title")
        if (typeof nextUrl === "string") setAddress(nextUrl)
        setSelectedTab(current => current?.targetId === selectedTabId ? {
          ...current,
          url: typeof nextUrl === "string" ? nextUrl : current.url,
          title: typeof nextTitle === "string" && nextTitle ? nextTitle : current.title,
        } : current)
        void capturePreview(controller.signal)
        return true
      } catch (error) {
        if (!controller.signal.aborted) notify(getErrorMessage(error), "error")
        return false
      } finally {
        if (!controller.signal.aborted) setBusyAction(undefined)
      }
    }
    const pending = controlTailRef.current.then(send)
    controlTailRef.current = pending
    return pending
  }, [request, selectedTabId, canControl, sessionQuery, capturePreview, notify])

  const controlInput = useBrowserInput<HTMLButtonElement>({
    onControl: previewSource && canControl && !isPreviewExpanded ? sendControl : undefined,
  })

  /** Show an opening row until the tab request and refresh finish. */
  const openPendingTab = async (url: string, callbacks: { onOpening?: () => void; onOpen: () => void; onError?: () => void }) => {
    const id = crypto.randomUUID()
    setOpeningTabs(current => [...current, { id, url }])
    callbacks.onOpening?.()
    try {
      await requestTab(url)
      callbacks.onOpen()
      await loadTabs()
    } catch (error) {
      callbacks.onError?.()
      notify(getErrorMessage(error), "error")
    } finally {
      setOpeningTabs(current => current.filter(tab => tab.id !== id))
    }
  }

  const openLibraryItem = (item: BrowserLibraryItem) => openPendingTab(item.url, { onOpen: () => setListMode("tabs") })

  const openNewTab = async () => {
    const enteredUrl = newTabUrl
    const url = getWebsiteUrl(enteredUrl)
    if (!url) {
      notify("Enter a full http:// or https:// URL.", "error")
      return
    }
    await openPendingTab(url, {
      onOpening: () => {
        setNewTabUrl("")
        setIsOpenFormVisible(false)
      },
      onOpen: () => notify("Tab opened.", "success"),
      onError: () => {
        setNewTabUrl(current => current || enteredUrl)
        setIsOpenFormVisible(true)
      },
    })
  }

  const availableTabs = tabs
  const needle = query.trim().toLocaleLowerCase()
  const filteredTabs = needle
    ? availableTabs.filter(tab => tab.title.toLocaleLowerCase().includes(needle) || tab.url.toLocaleLowerCase().includes(needle))
    : availableTabs

  const browserTypeForm = <form {...stylex.props(styles.typeBar)} onSubmit={event => {
    event.preventDefault()
    const text = controlText
    if (!text) return
    void sendControl({ action: "type", text }).then(isSent => { if (isSent) setControlText(current => current === text ? "" : current) })
  }}>
    <input {...stylex.props(styles.typeInput)} value={controlText} placeholder="Type into the focused field" aria-label="Text to type in browser" onChange={event => setControlText(event.target.value)} />
    <button {...stylex.props(styles.typeSubmit, styles.selectedSegment)} type="submit" disabled={!controlText || !!busyAction}>Type</button>
    <button type="button" {...stylex.props(styles.smallIconButton)} aria-label="Press Enter" disabled={!!busyAction} onClick={() => void sendControl({ action: "key", key: "Enter" })}><CornerDownLeft size={18} strokeWidth={ICON_STROKE} /></button>
  </form>

  return (
    <section ref={panelRef} {...stylex.props(styles.panel, isPhone && styles.phonePanel)} aria-label="Browser tabs" onKeyDown={event => {
      if (actionsOpen && event.key === "Escape") {
        event.preventDefault()
        event.stopPropagation()
        setActionsOpen(false)
        actionsButtonRef.current?.focus()
      }
    }}>
      {isPhone && !selectedTab ? <>
        <div {...stylex.props(styles.phoneBar)}>
          <button {...stylex.props(styles.iconButton, styles.drawerAction)} type="button" aria-label="Close browser" onClick={onClose}>
            <PanelLeft size={ICON_SIZE} strokeWidth={ICON_STROKE} aria-hidden="true" />
          </button>
        </div>
        <div {...stylex.props(styles.phoneTitleRow)}>
          <h2 {...stylex.props(styles.phoneHeading)}>Tabs</h2>
          {headerMeta}
        </div>
      </> : <header {...stylex.props(styles.header, selectedTab && styles.detailHeader)}>
        {selectedTab ? <button
          ref={backButtonRef}
          {...stylex.props(styles.iconButton)}
          type="button"
          aria-label="Back to tabs"
          disabled={!!busyAction}
          onClick={() => setSelectedTab(undefined)}
        >
          <ArrowLeft size={ICON_SIZE} strokeWidth={ICON_STROKE} />
        </button> : <span aria-hidden="true" />}
        {selectedTab ? <>
          <button type="button" aria-label={`${selectedTab.title || websiteUrl || "Untitled tab"}, Edit website address`} aria-expanded={editingAddress} title={selectedTab.url} {...stylex.props(styles.titlePill)}
            onClick={() => { setAddress(selectedTab.url); setEditingAddress(!editingAddress); setActionsOpen(false) }}>
            {selectedTab.title || websiteUrl || "Untitled tab"}
          </button>
          <button ref={actionsButtonRef} type="button" {...stylex.props(styles.iconButton)} aria-label="Tab actions" aria-expanded={actionsOpen}
            onClick={() => { setActionsOpen(!actionsOpen); setEditingAddress(false) }}><Ellipsis size={20} /></button>
        </> : <h2 {...stylex.props(styles.heading)}>Browser</h2>}
        <button {...stylex.props(styles.iconButton)} type="button" aria-label="Close browser" onClick={onClose}>
          <X size={ICON_SIZE} strokeWidth={ICON_STROKE} />
        </button>
      </header>}

      {selectedTab ? (
        <div {...stylex.props(styles.detail)}>
          {editingAddress && <form {...stylex.props(styles.addressBar)} onSubmit={event => {
            event.preventDefault()
            const url = getWebsiteUrl(address)
            if (!url) return notify("Enter a full http:// or https:// URL.", "error")
            void sendControl({ action: "navigate", url }).then(sent => { if (sent) setEditingAddress(false) })
          }}>
            <input autoFocus {...stylex.props(styles.addressInput)} aria-label="Website address" value={address} inputMode="url" autoCapitalize="none" autoCorrect="off" onChange={event => setAddress(event.target.value)} />
            <button type="submit" {...stylex.props(styles.smallIconButton)} aria-label="Go to address" disabled={!canControl || !!busyAction}>Go</button>
          </form>}
          {actionsOpen && <div role="group" aria-label="Tab actions" {...stylex.props(styles.actions)}>
            <Button disabled={!canControl || !!busyAction || previewStatus === "missing"} onClick={() => { setActionsOpen(false); void runTabAction("focus") }}><Focus size={16} />Focus</Button>
            <Button disabled={!!busyAction} onClick={() => { setActionsOpen(false); void runTabAction("open") }}><ExternalLink size={16} />Open copy</Button>
            <Button disabled={!!busyAction} aria-haspopup="dialog" onClick={() => { setActionsOpen(false); actionsButtonRef.current?.focus(); setIsConfirmingClose(true) }}><Trash2 size={16} />Close tab</Button>
          </div>}
          <div {...stylex.props(styles.previewFrame)}>
            {previewSource && !isSelectedTabAsleep && !isSelectedTabMissing && <button
              {...controlInput}
              type="button"
              aria-label="Control browser page"
              {...stylex.props(styles.controlPreview)}
            ><img {...stylex.props(styles.preview)} src={previewSource} alt={`Current view of ${selectedTab.title || "browser tab"}`} draggable={false} onLoad={() => setPreviewStatus("ready")} onError={() => { setPreviewStatus("error"); setPreviewFrame(undefined) }} /></button>}
            {(isSelectedTabAsleep || isSelectedTabMissing || previewStatus !== "ready") && <PreviewMessage status={isSelectedTabMissing ? "missing" : isSelectedTabAsleep ? "asleep" : previewStatus} />}
          </div>

          <div {...stylex.props(styles.navigationBar)}>
            <button type="button" {...stylex.props(styles.smallIconButton)} aria-label="Back" disabled={!canControl || !!busyAction} onClick={() => void sendControl({ action: "back" })}><ArrowLeft size={18} /></button>
            <button type="button" {...stylex.props(styles.smallIconButton)} aria-label="Forward" disabled={!canControl || !!busyAction} onClick={() => void sendControl({ action: "forward" })}><ArrowRight size={18} /></button>
            <button type="button" {...stylex.props(styles.smallIconButton)} aria-label="Reload" disabled={!canControl || !!busyAction} onClick={() => void sendControl({ action: "reload" })}><RotateCw size={18} /></button>
            <button type="button" aria-label="Expand browser view" disabled={!previewSource || !canControl} {...stylex.props(styles.smallIconButton)} onClick={() => setPreviewExpanded(true)}><Maximize2 size={18} /></button>
            {websiteUrl && <a aria-label={OPEN_IN_BROWSER_LABEL} href={websiteUrl} target="_blank" rel="noopener noreferrer external" {...stylex.props(styles.smallIconButton)}><ExternalLink size={18} /></a>}
          </div>
          {!isPreviewExpanded && <div {...stylex.props(styles.composer)}>
            {canControl && <button type="button" {...stylex.props(styles.modeSwitch)} aria-label={typingInPage ? "Type in page, Switch to Ask Aside" : "Ask Aside, Switch to Type in page"} onClick={() => setTypingInPage(!typingInPage)}>
              {typingInPage ? "Type in page" : "Ask Aside"}<ChevronsUpDown size={14} />
            </button>}
            {typingInPage && canControl ? browserTypeForm : <form {...stylex.props(styles.typeBar)} onSubmit={event => {
              event.preventDefault()
              if (instruction.trim() && canControl && !busyAction && previewStatus !== "asleep" && previewStatus !== "missing")
                onStart(`Use browser tab targetId=${escapeTabField(selectedTab.targetId)} (${escapeTabField(selectedTab.title)}, ${escapeTabField(selectedTab.url)}) and follow these instructions:\n\n${instruction.trim()}`)
            }}>
              <input {...stylex.props(styles.typeInput)} value={instruction} aria-label="Instructions for this tab" placeholder="Ask Aside about this page..." onChange={event => setInstruction(event.target.value)} />
              <button type="submit" {...stylex.props(styles.smallIconButton, styles.selectedSegment)} aria-label="Start in chat"
                disabled={!instruction.trim() || !!busyAction || !canControl || previewStatus === "asleep" || previewStatus === "missing"}><Send size={18} /></button>
            </form>}
          </div>}
        </div>
      ) : (
        <div {...stylex.props(styles.listView)}>
          <div role="group" aria-label="Browser library" {...stylex.props(styles.modeTabs)}>
            {(["tabs", "history", "bookmarks"] as const).map(mode => <button key={mode} type="button" aria-pressed={listMode === mode}
              {...stylex.props(styles.segment, listMode === mode && styles.selectedSegment)} onClick={() => setListMode(mode)}>
              {mode === "tabs" ? "Tabs" : mode === "history" ? "History" : "Bookmarks"}
            </button>)}
          </div>
          <div {...stylex.props(styles.searchRow)}>
            <label {...stylex.props(styles.searchBox)}>
              <Search size={18} strokeWidth={ICON_STROKE} />
              <span {...stylex.props(styles.srOnly)}>Search {listMode}</span>
              <input ref={searchInputRef} {...stylex.props(styles.searchInput)} value={query} placeholder={`Search ${listMode}`} onChange={(event) => setQuery(event.target.value)} />
            </label>
          </div>
          <div {...stylex.props(styles.listScope)}><div {...stylex.props(styles.meta)}>{listMode === "tabs" ? `${availableTabs.length + openingTabs.length} ${sessionId && !isShowingAllTabs ? 'chat tabs' : 'tabs'}` : `${libraryItems.length} ${listMode}`}</div>{listMode === "tabs" && <div {...stylex.props(styles.scopeActions)}>{sessionId && <Button aria-expanded={isShowingAllTabs} onClick={() => { listGenerationRef.current += 1; setTabs([]); setShowingAllTabs(current => !current) }}>{isShowingAllTabs ? 'Chat tabs' : 'Show all'}</Button>}</div>}</div>
          <div {...stylex.props(styles.list)}>
            {listMode === "tabs" && listError && <EmptyState title="Could not load tabs" detail={listError} />}
            {listMode === "tabs" && !listError && isLoadingTabs && tabs.length === 0 && <EmptyState title="Loading tabs…" detail="Chrome may take a moment to respond." />}
            {listMode === "tabs" && !listError && !isLoadingTabs && filteredTabs.length === 0 && openingTabs.length === 0 && <EmptyState title={availableTabs.length ? "No matching tabs" : "No browser tabs"} detail={availableTabs.length ? "Try a different search." : "Open a tab here or in Aside."} />}
            {listMode === "tabs" && openingTabs.map(tab => <div key={tab.id} role="status" {...stylex.props(styles.tabRow)}><Globe2 size={ICON_SIZE} aria-hidden="true" /><span {...stylex.props(styles.tabCopy)}><span {...stylex.props(styles.rowTitle)}>{new URL(tab.url).hostname}</span><span {...stylex.props(styles.rowMeta)}>Opening…</span></span></div>)}
            {listMode === "tabs" && filteredTabs.length > 0 && <div {...stylex.props(styles.tabGrid)}>{filteredTabs.map((tab) => (
              <div key={tab.targetId} {...stylex.props(styles.tabCardWrap, tab.active && styles.activeTabCard)}>
                <button data-browser-tab={tab.targetId} title={tab.title || "Untitled tab"} aria-label={tab.title || "Untitled tab"} {...stylex.props(styles.tabCard)} type="button" onClick={() => setSelectedTab(tab)}>
                  <TabThumbnail tab={tab} request={request} sessionQuery={sessionQuery} isLarge />
                </button>
                <div {...stylex.props(styles.cardFooter)}>
                  <span {...stylex.props(styles.tabCardCopy)}>
                    {isPhone && <small className="browser-domain">{tab.active && <i aria-label="Active tab" />}{tabDomain(tab.url)}{tab.loaded === false && ' · Asleep'}</small>}
                    <strong {...stylex.props(styles.rowTitle, styles.cardTitle)}>{tab.title || "Untitled tab"}</strong>
                    {!isPhone && <span {...stylex.props(styles.rowMeta)}>{tab.loaded === false ? "Asleep" : tab.active ? "Active" : "Available"}</span>}
                  </span>
                  <button type="button" data-tab-close="" aria-label="Close tab" aria-haspopup="dialog" {...stylex.props(styles.tabCardClose)} onClick={() => { setCloseCandidate(tab); setIsConfirmingClose(true) }}><X size={16} aria-hidden="true" /></button>
                </div>
              </div>
            ))}</div>}
            {listMode !== "tabs" && libraryError && <EmptyState title="Could not load browser data" detail={libraryError} />}
            {listMode !== "tabs" && isLoadingLibrary && libraryItems.length === 0 && <EmptyState title={`Loading ${listMode}…`} detail="" />}
            {listMode !== "tabs" && !isLoadingLibrary && !libraryError && libraryItems.length === 0 && <EmptyState title={`No ${listMode}`} detail={query ? "Try a different search." : "Nothing is available yet."} />}
            {listMode !== "tabs" && libraryItems.map(item => <button key={item.id} type="button" {...stylex.props(styles.tabRow)} onClick={() => void openLibraryItem(item)}>{item.favicon ? <img src={item.favicon} alt="" {...stylex.props(styles.libraryIcon)} /> : listMode === "history" ? <History size={ICON_SIZE} /> : <Bookmark size={ICON_SIZE} />}<span {...stylex.props(styles.tabCopy)}><span {...stylex.props(styles.rowTitle)}>{item.title}</span><span {...stylex.props(styles.rowMeta)}>{item.detail ?? new URL(item.url).hostname}</span></span></button>)}
            {listMode === "tabs" && <Button {...stylex.props(styles.openDisclosure)} aria-haspopup="dialog" onClick={() => setIsOpenFormVisible(true)}><ExternalLink size={18} strokeWidth={ICON_STROKE} />Open a tab</Button>}
            <AnimatePresence>{isOpenFormVisible && <Dialog title="Open a tab" initialFocus={() => document.getElementById('new-browser-tab-url')} onClose={() => setIsOpenFormVisible(false)}>
              <form onSubmit={(event) => { event.preventDefault(); void openNewTab() }}>
                <DialogDescription>Enter the address of the website to open in Aside.</DialogDescription>
                  <input
                    id="new-browser-tab-url"
                    {...stylex.props(ui.field)}
                    type="url" inputMode="url" autoCapitalize="none" autoCorrect="off"
                    value={newTabUrl}
                    placeholder="https://example.com"
                    onChange={(event) => setNewTabUrl(event.target.value)}
                    aria-label="Website address"
                  />
                <DialogActions><Button onClick={() => setIsOpenFormVisible(false)}>Cancel</Button><Button variant="primary" type="submit" disabled={!newTabUrl.trim()}>Open</Button></DialogActions>
              </form>
            </Dialog>}</AnimatePresence>
          </div>
        </div>
      )}
      <AnimatePresence>{isConfirmingClose && (closeCandidate ?? selectedTab) && <Dialog title="Close this tab?" initialFocus={cancelCloseRef} onClose={() => { setIsConfirmingClose(false); setCloseCandidate(undefined) }}><DialogDescription>{(closeCandidate ?? selectedTab)?.title || "Untitled tab"}</DialogDescription><DialogActions><Button ref={cancelCloseRef} onClick={() => { setIsConfirmingClose(false); setCloseCandidate(undefined) }}>Cancel</Button><Button variant="danger" disabled={!!busyAction} onClick={() => { const candidate = closeCandidate; setCloseCandidate(undefined); void runTabAction("close", candidate) }}>Close tab</Button></DialogActions></Dialog>}</AnimatePresence>
      <AnimatePresence>{isPreviewExpanded && previewSource && selectedTab && !isSelectedTabAsleep && !isSelectedTabMissing && <ImagePreview kind="browser" key={selectedTab.targetId} src={previewSource} title={selectedTab.title || "Browser"} url={websiteUrl} onControl={sendControl} browserInput={canControl && browserTypeForm} onClose={() => setPreviewExpanded(false)} />}</AnimatePresence>
    </section>
  )

}

function TabThumbnail({ tab, request, sessionQuery, isLarge = false }: { tab: BrowserTab; request: BrowserPanelProps["request"]; sessionQuery: string; isLarge?: boolean }) {
  const [src, setSrc] = useState<string>()
  const [isVisible, setIsVisible] = useState(false)
  const thumbnailRef = useRef<HTMLSpanElement>(null)
  const objectUrlRef = useRef<string | undefined>(undefined)
  const isAsleep = tab.loaded === false

  useEffect(() => {
    const element = thumbnailRef.current
    if (!element) return
    const observer = new IntersectionObserver(([entry]) => setIsVisible(entry.isIntersecting))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  const capture = useCallback(async (signal: AbortSignal) => {
    try {
      const response = await request(`/api/tabs/${encodeURIComponent(tab.targetId)}/shot?fresh=true${sessionQuery}`, { cache: "no-store", signal })
      const blob = await response.blob()
      if (signal.aborted || !blob.type.startsWith("image/")) return
      const previousUrl = objectUrlRef.current
      objectUrlRef.current = URL.createObjectURL(blob)
      setSrc(objectUrlRef.current)
      if (previousUrl) URL.revokeObjectURL(previousUrl)
    } catch {
      // Keep the last thumbnail while the next automatic capture retries.
    }
  }, [request, tab.targetId, sessionQuery])

  useAutoRefresh(capture, THUMBNAIL_REFRESH_INTERVAL_MS, isVisible && !isAsleep)

  useEffect(() => {
    return () => {
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current)
    }
  }, [])
  return (
    <span ref={thumbnailRef} {...stylex.props(styles.thumbnail, isLarge && styles.largeThumbnail)}>
      {src && !isAsleep ? <img {...stylex.props(styles.thumbnailImage)} src={src} alt="" /> : tab.favicon ? <img {...stylex.props(styles.favicon)} src={tab.favicon} alt="" /> : <Globe2 size={20} strokeWidth={ICON_STROKE} />}
    </span>
  )
}

function PreviewMessage({ status }: { status: PreviewStatus }) {
  if (status === "asleep") return <div {...stylex.props(styles.previewMessage)}><strong>This tab is asleep</strong><span>Open a copy to load it again.</span></div>
  if (status === "missing") return <div {...stylex.props(styles.previewMessage)}><strong>This tab is no longer available</strong><span>The tab list updates automatically.</span></div>
  return <div role="status" aria-live="polite" {...stylex.props(styles.previewActivity)}>
    <span aria-hidden="true" {...stylex.props(styles.previewSpinner)} />
    <span {...stylex.props(styles.srOnly)}>{status === "error" ? "Restoring browser preview" : "Loading browser preview"}</span>
  </div>
}

function EmptyState({ title, detail }: { title: string; detail: string }) {
  return <div {...stylex.props(styles.empty)}><strong>{title}</strong><span>{detail}</span></div>
}


function getErrorStatus(error: unknown) {
  if (typeof error !== "object" || error === null) return undefined
  const status = Reflect.get(error, "status")
  return typeof status === "number" ? status : undefined
}

function getErrorMessage(error: unknown) {
  if (error instanceof DOMException && error.name === "TimeoutError") return formatRequestError({ status: 504 })
  if (getErrorStatus(error) === 404) return "This tab is no longer available."
  if (getErrorStatus(error) === 422) return "Aside can only close tabs it opened. Close this one on your Mac."
  return formatRequestError({ message: error instanceof Error ? error.message : undefined })
}

const styles = stylex.create({
  panel: { display: "flex", flexDirection: "column", width: "100%", height: "min(708px, calc(100dvh - 60px - var(--safe-bottom)))", minWidth: 0, overflow: "hidden", backgroundColor: tokens.canvas, color: tokens.text, fontFamily: tokens.font },
  phonePanel: { flex: 1, height: "100%", minHeight: 0 },
  phoneBar: { display: "flex", alignItems: "center", justifyContent: "space-between", minHeight: 52, padding: "4px 12px 6px max(12px, var(--safe-left))", flexShrink: 0 },
  drawerAction: { borderWidth: 1, borderStyle: "solid", borderColor: tokens.controlBorder, backgroundColor: { default: tokens.surfaceElevated, ":hover": tokens.hover } },
  phoneTitleRow: { display: "flex", alignItems: "center", justifyContent: "space-between", padding: "0 16px 8px max(16px, var(--safe-left))", flexShrink: 0 },
  phoneHeading: { margin: 0, fontSize: "1.35rem", fontWeight: 700, letterSpacing: "-.6px", lineHeight: 1.15 },
  header: { minHeight: 58, display: "grid", gridTemplateColumns: "44px 1fr 44px", alignItems: "center", padding: "7px 12px", borderBottomWidth: 1, borderBottomStyle: "solid", borderBottomColor: tokens.border },
  heading: { margin: 0, textAlign: "center", fontSize: '1.0625rem', lineHeight: 1.2, fontWeight: 650 },
  iconButton: { width: 44, height: 44, padding: 0, borderWidth: 0, borderRadius: 999, display: "inline-flex", alignItems: "center", justifyContent: "center", color: tokens.text, backgroundColor: { default: "transparent", ":hover": tokens.hover } },
  listView: { display: "flex", flexDirection: "column", minHeight: 0, flex: 1 },
  searchRow: { display: "flex", gap: 8, padding: "14px 16px 8px" },
  modeTabs: { display: "flex", padding: 3, margin: "10px 12px 0", borderRadius: 24, backgroundColor: tokens.surface },
  segment: { flex: 1, minHeight: 44, minWidth: 44, borderWidth: 0, borderRadius: 22, padding: "0 6px", color: tokens.muted, backgroundColor: "transparent", fontWeight: 600 },
  typeSubmit: { minWidth: 44, minHeight: 44, borderWidth: 0, borderRadius: 22, padding: "0 8px" },
  selectedSegment: { color: tokens.primaryForeground, backgroundColor: tokens.primary },
  searchBox: { minWidth: 0, flex: 1, height: 44, display: "flex", alignItems: "center", gap: 9, padding: "0 13px", borderRadius: 14, backgroundColor: tokens.surface, color: tokens.muted },
  searchInput: { minWidth: 0, width: "100%", height: "100%", padding: 0, borderWidth: 0, outline: 0, backgroundColor: "transparent", color: tokens.text, fontFamily: tokens.font, fontSize: '1rem' },
  meta: { padding: "2px 18px 9px", color: tokens.muted, fontSize: '0.75rem' },
  list: { minHeight: 0, flex: 1, overflowY: "auto", overscrollBehavior: "contain", padding: "0 10px 18px" },
  tabRow: { width: "100%", minHeight: 76, display: "flex", alignItems: "center", gap: 12, padding: "9px 8px", borderWidth: 0, borderRadius: 14, textAlign: "left", backgroundColor: { default: "transparent", ":hover": tokens.surface }, color: tokens.text, fontFamily: tokens.font },
  tabGrid: { display: "grid", gridTemplateColumns: { default: "repeat(auto-fill, minmax(150px, 1fr))", "@media (max-width: 700px)": "repeat(2, minmax(0, 1fr))" }, gap: 12, padding: "4px 2px 12px" },
  tabCardWrap: { minWidth: 0, alignSelf: "start", overflow: "hidden", borderWidth: 1, borderStyle: "solid", borderColor: tokens.border, borderRadius: 16, backgroundColor: tokens.surface },
  tabCardClose: { width: 44, height: 44, flexShrink: 0, display: "grid", placeItems: "center", borderWidth: 0, borderLeftWidth: 1, borderLeftStyle: "solid", borderLeftColor: tokens.border, backgroundColor: "transparent", color: tokens.muted },
  tabCard: { display: "block", width: "100%", padding: 0, borderWidth: 0, backgroundColor: tokens.surface },
  activeTabCard: { borderColor: tokens.primary, boxShadow: "0 0 0 1px var(--primary)" },
  cardFooter: { display: "flex", alignItems: "center", minHeight: 48 },
  tabCardCopy: { flex: 1, minWidth: 0, display: "grid", gap: 2, padding: "4px 8px" },
  cardTitle: { WebkitLineClamp: 1, fontSize: '0.8125rem', fontWeight: 650 },
  largeThumbnail: { width: "100%", height: "auto", aspectRatio: "4 / 3", borderWidth: 0, borderRadius: 0, borderBottomWidth: 1, borderBottomStyle: "solid", borderBottomColor: tokens.border },
  thumbnail: { width: 84, height: 56, flexShrink: 0, display: "grid", placeItems: "center", overflow: "hidden", borderRadius: 10, borderWidth: 1, borderStyle: "solid", borderColor: tokens.border, backgroundColor: tokens.surface, color: tokens.muted },
  thumbnailImage: { display: "block", width: "100%", height: "100%", objectFit: "cover" },
  favicon: { width: 22, height: 22, objectFit: "contain" },
  tabCopy: { minWidth: 0, display: "flex", flexDirection: "column", gap: 4 },
  rowTitle: { overflow: "hidden", display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflowWrap: "anywhere", fontSize: '0.9375rem', lineHeight: 1.35, fontWeight: 560 },
  rowMeta: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: tokens.muted, fontSize: '0.75rem' },
  detail: { position: "relative", minHeight: 0, flex: 1, overflowY: "auto", overscrollBehavior: "contain", padding: "8px 2px", display: "flex", flexDirection: "column", gap: 6 },
  detailHeader: { gridTemplateColumns: "44px minmax(0, 1fr) 44px 44px" },
  titlePill: { minWidth: 0, minHeight: 44, borderWidth: 0, borderRadius: 22, padding: "0 12px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", backgroundColor: tokens.surface, color: tokens.text, fontWeight: 600 },
  actions: { position: "absolute", right: 12, top: 4, zIndex: 2, display: "grid", padding: 4, borderRadius: 16, backgroundColor: tokens.surface, borderWidth: 1, borderStyle: "solid", borderColor: tokens.border },
  previewFrame: { position: "relative", flex: 1, minHeight: 300, gridTemplateRows: "minmax(0, 1fr)", gridTemplateColumns: "minmax(0, 1fr)", display: "grid", placeItems: "center", overflow: "hidden", borderWidth: 1, borderStyle: "solid", borderColor: tokens.border, borderRadius: 16, backgroundColor: tokens.surface },
  preview: { display: "block", width: "100%", height: "100%", objectFit: "contain", backgroundColor: tokens.canvas },
  controlPreview: { width: "100%", height: "100%", minHeight: 0, padding: 0, borderWidth: 0, overflow: "hidden", backgroundColor: "transparent", touchAction: "none", overscrollBehavior: "none", cursor: "crosshair" },
  previewMessage: { display: "flex", flexDirection: "column", alignItems: "center", gap: 5, padding: 24, textAlign: "center", color: tokens.muted, fontSize: '0.8125rem' },
  previewActivity: { position: "absolute", inset: 0, display: "grid", placeItems: "center", pointerEvents: "none" },
  previewSpinner: { width: 22, height: 22, borderRadius: 999, borderWidth: 2, borderStyle: "solid", borderColor: tokens.border, borderTopColor: tokens.text, animationName: stylex.keyframes({ to: { transform: "rotate(360deg)" } }), animationDuration: "800ms", animationTimingFunction: "linear", animationIterationCount: "infinite" },
  listScope: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
  scopeActions: { display: "flex", gap: 6, paddingRight: 10 },
  addressBar: { display: "flex", alignItems: "center", minWidth: 0, marginTop: 6, borderRadius: 12, backgroundColor: tokens.surface, padding: "0 4px 0 10px" },
  addressInput: { flex: 1, minWidth: 0, height: 44, padding: 0, borderWidth: 0, outline: 0, backgroundColor: "transparent", color: tokens.muted, fontFamily: tokens.font, fontSize: "0.75rem" },
  navigationBar: { display: "flex", justifyContent: "space-around", alignItems: "center", borderRadius: 22, backgroundColor: tokens.surface },
  smallIconButton: { width: 44, height: 44, flexShrink: 0, display: "grid", placeItems: "center", padding: 0, borderWidth: 0, borderRadius: 12, backgroundColor: { default: "transparent", ":hover": tokens.hover }, color: tokens.text },
  composer: { display: "flex", alignItems: "center", borderRadius: 24, padding: 3, backgroundColor: tokens.surface },
  modeSwitch: { display: "flex", alignItems: "center", gap: 2, minHeight: 44, padding: "0 6px", borderWidth: 0, borderRightWidth: 1, borderRightStyle: "solid", borderRightColor: tokens.border, backgroundColor: "transparent", color: tokens.text, fontSize: ".75rem" },
  typeBar: { display: "flex", alignItems: "center", flex: 1, minWidth: 0, gap: 3, borderRadius: 24, backgroundColor: tokens.surface },
  typeInput: { flex: 1, minWidth: 0, height: 44, padding: "0 8px", borderWidth: 0, outline: 0, backgroundColor: "transparent", color: tokens.text, fontFamily: tokens.font, fontSize: "0.875rem" },
  libraryIcon: { width: 24, height: 24, flexShrink: 0, objectFit: "contain" },
  empty: { minHeight: 220, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 7, padding: 28, textAlign: "center", color: tokens.muted, fontSize: '0.875rem' },
  openDisclosure: { width: '100%', marginTop: 8 },
  srOnly: { position: "absolute", width: 1, height: 1, padding: 0, margin: -1, overflow: "hidden", clip: "rect(0, 0, 0, 0)", whiteSpace: "nowrap", borderWidth: 0 },
})
