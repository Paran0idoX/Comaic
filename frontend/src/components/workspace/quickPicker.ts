export type QuickPickerItem = {
  key: string
  dataImageId?: number | string
  imageUrl: string | null
  label: string
  subtitle?: string | null
  ariaLabel: string
  statusLabel: string
  isFinal: boolean
  canConfirm: boolean
  confirmLabel: string
  confirmButtonClass?: string
  confirmLoading?: boolean
  confirmDisabled?: boolean
}

export type QuickPickerSection = {
  key: string
  title?: string
  items: QuickPickerItem[]
}

export type QuickPickerContextReference = {
  key: string
  url: string
  label: string
}

export type QuickPickerContext = {
  summary?: string | null
  characterAction?: string | null
  dialogue?: string | null
  references?: QuickPickerContextReference[]
}

export type QuickPickerKeyEventLike = {
  key: string
  ctrlKey?: boolean
  metaKey?: boolean
  altKey?: boolean
  shiftKey?: boolean
  repeat?: boolean
  isComposing?: boolean
  target?: unknown
}

export type QuickPickerKeyState = {
  locked: boolean
  busy: boolean
  viewerOpen: boolean
  canPrevious: boolean
  canNext: boolean
  items: readonly QuickPickerItem[]
  highlightedKey: string | null
  numberKeyAction: 'confirm' | 'highlight'
}

export type QuickPickerKeyAction =
  | { type: 'none' }
  | { type: 'closeViewer' }
  | { type: 'closeDialog' }
  | { type: 'move'; direction: -1 | 1 }
  | { type: 'highlight'; item: QuickPickerItem }
  | { type: 'confirm'; item: QuickPickerItem }
  | { type: 'zoom'; item: QuickPickerItem }

/** 判断键盘事件目标是否处于输入控件内，避免在下拉搜索或文本框内输入时误触发快捷键。 */
export const isEditableTarget = (target: unknown): boolean => {
  if (!target || typeof target !== 'object') return false
  const el = target as {
    tagName?: string
    isContentEditable?: boolean
    getAttribute?: (name: string) => string | null
    closest?: (selector: string) => unknown
  }
  const tag = typeof el.tagName === 'string' ? el.tagName.toUpperCase() : ''
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true
  if (el.isContentEditable) return true
  if (typeof el.getAttribute === 'function') {
    const role = el.getAttribute('role')
    if (
      role === 'combobox' ||
      role === 'textbox' ||
      role === 'searchbox' ||
      role === 'listbox' ||
      role === 'radio' ||
      role === 'tab' ||
      role === 'option' ||
      role === 'menuitem'
    ) {
      return true
    }
  }
  if (typeof el.closest === 'function') {
    if (el.closest('.el-select-dropdown, .el-select__wrapper, .el-segmented, [contenteditable="true"]')) {
      return true
    }
  }
  return false
}

/** 判断当前目标是否位于已展开的下拉框/组合框内，避免把普通折叠面板按钮误判为弹出菜单而阻断 Esc 关闭弹窗。 */
export const isExpandedPopupTarget = (target: unknown): boolean => {
  if (!target || typeof target !== 'object') return false
  const el = target as {
    getAttribute?: (name: string) => string | null
    closest?: (selector: string) => unknown
  }
  if (typeof el.getAttribute === 'function') {
    const expanded = el.getAttribute('aria-expanded') === 'true'
    const role = el.getAttribute('role')
    const hasPopup = Boolean(el.getAttribute('aria-haspopup'))
    if (expanded && (role === 'combobox' || hasPopup)) {
      return true
    }
  }
  if (typeof el.closest === 'function') {
    if (
      el.closest(
        '[role="combobox"][aria-expanded="true"], [aria-haspopup][aria-expanded="true"], .el-select [aria-expanded="true"], .el-select-dropdown',
      )
    ) {
      return true
    }
  }
  return false
}

/** 判断键盘事件目标是否位于非图片触发器的交互按钮或链接上，避免 Space 劫持常规按钮的原生点击。 */
export const isOtherInteractiveButton = (target: unknown): boolean => {
  if (!target || typeof target !== 'object') return false
  const el = target as {
    tagName?: string
    classList?: { contains?: (cls: string) => boolean }
    closest?: (selector: string) => { classList?: { contains?: (cls: string) => boolean } } | null
  }
  const tag = typeof el.tagName === 'string' ? el.tagName.toUpperCase() : ''
  if (tag === 'A' || tag === 'SUMMARY') return true
  if (tag === 'BUTTON') {
    return !(el.classList?.contains?.('quick-image-trigger') ?? false)
  }
  if (typeof el.closest === 'function') {
    const btn = el.closest('button, a, summary')
    if (btn) {
      return !(btn.classList?.contains?.('quick-image-trigger') ?? false)
    }
  }
  return false
}

/**
 * 统一解析暗室快速选图的键盘快捷键：
 * - Esc：大图放大打开时优先关闭放大层；下拉展开时交给下拉框自行收起；其余非保存态关闭弹窗
 * - ← / →：在非输入、非锁定状态下切换上/下一页或对象
 * - 1–4：快速选定对应序位候选（按 numberKeyAction 触发确认或高亮）
 * - Space：在非普通按钮焦点下放大当前高亮候选（未高亮时放大首张有图候选）
 */
export const resolveQuickPickerKeyAction = (
  event: QuickPickerKeyEventLike,
  state: QuickPickerKeyState,
): QuickPickerKeyAction => {
  if (
    event.ctrlKey ||
    event.metaKey ||
    event.altKey ||
    event.isComposing ||
    event.key === 'Process' ||
    event.repeat
  ) {
    return { type: 'none' }
  }

  if (event.key === 'Escape') {
    if (state.viewerOpen) return { type: 'closeViewer' }
    if (isExpandedPopupTarget(event.target)) return { type: 'none' }
    if (!state.busy) return { type: 'closeDialog' }
    return { type: 'none' }
  }

  if (state.viewerOpen || state.locked || isEditableTarget(event.target)) {
    return { type: 'none' }
  }

  if (event.key === 'ArrowLeft') {
    return state.canPrevious ? { type: 'move', direction: -1 } : { type: 'none' }
  }

  if (event.key === 'ArrowRight') {
    return state.canNext ? { type: 'move', direction: 1 } : { type: 'none' }
  }

  if (event.key === ' ' || event.key === 'Spacebar') {
    if (isOtherInteractiveButton(event.target)) {
      return { type: 'none' }
    }
    const focusedKey =
      event.target &&
      typeof event.target === 'object' &&
      typeof (event.target as { closest?: (s: string) => { getAttribute?: (a: string) => string | null } | null }).closest === 'function'
        ? (event.target as { closest: (s: string) => { getAttribute?: (a: string) => string | null } | null })
            .closest('[data-image-key]')
            ?.getAttribute?.('data-image-key') ?? null
        : null
    const focusedItem = focusedKey
      ? state.items.find((item) => item.key === focusedKey && Boolean(item.imageUrl)) ?? null
      : null
    const highlighted = state.highlightedKey
      ? state.items.find((item) => item.key === state.highlightedKey)
      : null
    const target =
      focusedItem ??
      (highlighted?.imageUrl ? highlighted : null) ??
      state.items.find((item) => Boolean(item.imageUrl)) ??
      null
    return target ? { type: 'zoom', item: target } : { type: 'none' }
  }

  if (event.key === '1' || event.key === '2' || event.key === '3' || event.key === '4') {
    const index = Number(event.key) - 1
    const item = state.items[index]
    if (!item) return { type: 'none' }
    if (
      state.numberKeyAction === 'confirm' &&
      item.canConfirm &&
      !item.isFinal &&
      !item.confirmDisabled
    ) {
      return { type: 'confirm', item }
    }
    return { type: 'highlight', item }
  }

  return { type: 'none' }
}
