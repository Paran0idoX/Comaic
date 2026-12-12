import { ElMessageBox } from 'element-plus'
import {
  computed,
  getCurrentInstance,
  onScopeDispose,
  toValue,
  watch,
  type ComputedRef,
  type MaybeRefOrGetter,
} from 'vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave } from 'vue-router'

export type UseUnsavedGuardOptions = {
  /** 是否存在未保存修改（支持 Ref、ComputedRef 或 getter 函数）。 */
  isDirty: MaybeRefOrGetter<boolean>
  /** 自定义确认弹窗标题。 */
  title?: MaybeRefOrGetter<string>
  /** 自定义确认弹窗正文。 */
  message?: MaybeRefOrGetter<string>
  /** 确认离开按钮文案。 */
  confirmLabel?: MaybeRefOrGetter<string>
  /** 留在本页按钮文案。 */
  cancelLabel?: MaybeRefOrGetter<string>
  /** 自定义离开确认回调，便于抽屉或单测替换默认 ElMessageBox。 */
  confirmLeave?: () => Promise<boolean> | boolean
  /** 是否注册 vue-router 的 onBeforeRouteLeave 钩子（默认开启）。 */
  enableRouteGuard?: boolean
}

export type UseUnsavedGuardReturn = {
  dirty: ComputedRef<boolean>
  confirmDiscard: () => Promise<boolean>
  bypassNextLeave: () => void
  dispose: () => void
}

/**
 * 统一拦截未保存修改的路由离开与浏览器刷新/关闭。
 * 仅在存在脏数据时挂载 window.beforeunload，保持干净页面的 bfcache 性能，并在作用域销毁时自动清理。
 */
export const useUnsavedGuard = (options: UseUnsavedGuardOptions): UseUnsavedGuardReturn => {
  const dirty = computed(() => Boolean(toValue(options.isDirty)))

  // 在具备组件上下文时读取 vue-i18n 文案；单测或非组件作用域可平滑回退到默认提示。
  let translate: ((key: string) => string) | null = null
  if (getCurrentInstance()) {
    try {
      const { t } = useI18n()
      translate = (key: string) => t(key)
    } catch {
      translate = null
    }
  }

  let bypassOnce = false
  let beforeUnloadBound = false
  let pendingConfirm: Promise<boolean> | null = null

  const resolveCopy = (
    override: MaybeRefOrGetter<string> | undefined,
    i18nKey: string,
    fallback: string,
  ): string => {
    const custom = override !== undefined ? toValue(override) : ''
    if (custom) return custom
    if (translate) {
      const localized = translate(i18nKey)
      if (localized && localized !== i18nKey) return localized
    }
    return fallback
  }

  const handleBeforeUnload = (event: BeforeUnloadEvent) => {
    if (!dirty.value || bypassOnce) return
    event.preventDefault()
    // 兼容主流浏览器触发系统级离页确认弹窗。
    event.returnValue = ''
  }

  const attachBeforeUnload = () => {
    if (beforeUnloadBound || typeof window === 'undefined') return
    window.addEventListener('beforeunload', handleBeforeUnload)
    beforeUnloadBound = true
  }

  const detachBeforeUnload = () => {
    if (!beforeUnloadBound || typeof window === 'undefined') return
    window.removeEventListener('beforeunload', handleBeforeUnload)
    beforeUnloadBound = false
  }

  const stopWatch = watch(
    dirty,
    (isDirtyNow) => {
      if (isDirtyNow) {
        attachBeforeUnload()
      } else {
        detachBeforeUnload()
      }
    },
    { immediate: true },
  )

  const confirmDiscard = async (): Promise<boolean> => {
    if (!dirty.value) return true
    if (pendingConfirm) return pendingConfirm

    const run = async (): Promise<boolean> => {
      if (options.confirmLeave) {
        return Boolean(await options.confirmLeave())
      }
      try {
        await ElMessageBox.confirm(
          resolveCopy(
            options.message,
            'unsavedGuard.message',
            'You have unsaved changes that will be lost if you leave.',
          ),
          resolveCopy(options.title, 'unsavedGuard.title', 'Unsaved changes'),
          {
            type: 'warning',
            confirmButtonText: resolveCopy(
              options.confirmLabel,
              'unsavedGuard.confirm',
              'Leave without saving',
            ),
            cancelButtonText: resolveCopy(
              options.cancelLabel,
              'unsavedGuard.cancel',
              'Keep editing',
            ),
            distinguishCancelAndClose: true,
          },
        )
        return true
      } catch {
        return false
      }
    }

    pendingConfirm = run().finally(() => {
      pendingConfirm = null
    })
    return pendingConfirm
  }

  if (options.enableRouteGuard !== false) {
    onBeforeRouteLeave(async () => {
      if (bypassOnce) {
        bypassOnce = false
        return true
      }
      if (!dirty.value) return true
      return confirmDiscard()
    })
  }

  const bypassNextLeave = () => {
    bypassOnce = true
  }

  const dispose = () => {
    stopWatch()
    detachBeforeUnload()
    bypassOnce = false
  }

  onScopeDispose(dispose)

  return {
    dirty,
    confirmDiscard,
    bypassNextLeave,
    dispose,
  }
}
