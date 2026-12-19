<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import { versions as fetchDrawingVersions } from '@/api/drawings'
import { listProjectScripts } from '@/api/scripts'
import { useDrawingScopeStore } from '@/stores/drawingScope'
import { useProjectContextStore } from '@/stores/projectContext'
import { positiveId } from '@/utils/workspaceActivity'

// 无头画风版本作用域协调器：由 AppShell 挂载，负责路由参数同步、HTTP 代理作用域与视图门控；可见选择器由页内 DrawingVersionSelector 承担。
const emit = defineEmits<{ ready: [key: string | null] }>()

const route = useRoute()
const router = useRouter()
const project = useProjectContextStore()
const drawingScope = useDrawingScopeStore()
const { readyKey, status, versions } = storeToRefs(drawingScope)
const { t } = useI18n()

const drawingPaths = ['/visual-settings', '/image-specs', '/image-generation']
const active = computed(() => drawingPaths.includes(route.path))
const projectId = computed(() => positiveId(route.query.project_id) ?? project.selectedProjectId)
const scriptId = computed(
  () => positiveId(route.query.script_id) ?? project.getLastScriptId(projectId.value),
)
const selected = computed(() => positiveId(route.query.drawing_version_id))

const createOpen = ref(false)
const busy = ref(false)
const name = ref('')
const style = ref('')

let loadId = 0

watch(
  readyKey,
  (key) => {
    emit('ready', key)
  },
  { immediate: true },
)

const openCreateDialog = () => {
  name.value = t('workbench.defaultDrawingName', { n: versions.value.length + 1 })
  style.value = ''
  createOpen.value = true
}

const createFirstVersion = async () => {
  const pid = projectId.value
  const sid = scriptId.value
  if (!pid || !sid || !name.value.trim() || busy.value) return
  busy.value = true
  const token = loadId
  try {
    drawingScope.projectId = pid
    drawingScope.scriptId = sid
    const created = await drawingScope.createVersion(name.value, style.value)
    if (token !== loadId) return
    createOpen.value = false
    await router.replace({
      query: {
        ...route.query,
        project_id: String(pid),
        script_id: String(created.script_id),
        drawing_version_id: String(created.id),
      },
    })
    ElMessage.success(t('workbench.versionSaved'))
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : t('workbench.scopeError'))
  } finally {
    busy.value = false
  }
}

watch(
  [active, projectId, scriptId, selected],
  async ([enabled, pid, sid, versionId], previous) => {
    const token = ++loadId
    createOpen.value = false
    drawingScope.resetScope(enabled)
    if (!enabled) return
    try {
      if (!pid) {
        await project.refreshProjects()
        if (token === loadId && !project.selectedProjectId) {
          drawingScope.status = 'needsScript'
        }
        return
      }
      if (project.selectedProjectId !== pid) {
        project.selectedProjectId = pid
      }
      drawingScope.projectId = pid
      const scripts = await listProjectScripts(pid)
      if (token !== loadId) return
      if (!scripts.length) {
        drawingScope.status = 'needsScript'
        return
      }
      if (!sid || !scripts.some((item) => item.id === sid)) {
        if (sid && route.query.script_id) {
          drawingScope.status = 'scopeError'
          return
        }
        await router.replace({
          query: {
            ...route.query,
            project_id: String(pid),
            script_id: String(scripts[0]!.id),
            drawing_version_id: undefined,
          },
        })
        return
      }
      drawingScope.scriptId = sid
      const items = await fetchDrawingVersions(sid)
      if (token !== loadId) return
      drawingScope.versions = items
      if (!items.length) {
        drawingScope.status = 'firstDrawing'
        return
      }
      const last = drawingScope.readRememberedVersion(sid)
      const changedScript = previous?.[2] && previous[2] !== sid && previous[3] === versionId
      const requested = changedScript ? null : versionId
      // 未显式指定 URL drawing_version_id 时优先命中本地记忆，否则自动回退首个画风版本，避免新浏览器直接报 scopeError。
      const resolved =
        items.find((item) => item.id === (requested ?? last)) ?? (!requested ? items[0] : null)
      if (!resolved) {
        drawingScope.status = 'scopeError'
        return
      }
      if (selected.value !== resolved.id || !route.query.script_id || !route.query.project_id) {
        await router.replace({
          query: {
            ...route.query,
            project_id: String(pid),
            script_id: String(sid),
            drawing_version_id: String(resolved.id),
          },
        })
        if (token !== loadId) return
      }
      drawingScope.setActiveVersion(resolved, pid)
    } catch {
      if (token === loadId) {
        drawingScope.status = 'scopeError'
      }
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  ++loadId
  drawingScope.resetScope(false)
})
</script>

<template>
  <div v-if="active" class="drawing-coordinator">
    <el-dialog
      v-model="createOpen"
      append-to-body
      :title="t('workbench.newDrawing')"
      width="min(510px, 94vw)"
      :close-on-click-modal="false"
    >
      <el-form label-position="top" @submit.prevent="createFirstVersion">
        <el-form-item :label="t('workbench.versionName')" required>
          <el-input
            v-model="name"
            maxlength="100"
            :placeholder="t('workbench.versionNamePlaceholder')"
          />
        </el-form-item>
        <el-form-item :label="t('workbench.versionStyle')">
          <el-input
            v-model="style"
            type="textarea"
            :rows="4"
            maxlength="4000"
            :placeholder="t('workbench.stylePlaceholder')"
          />
        </el-form-item>
        <p class="drawing-coordinator__hint">{{ t('workbench.newDrawingHint') }}</p>
      </el-form>
      <template #footer>
        <el-button :disabled="busy" @click="createOpen = false">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button
          type="primary"
          :loading="busy"
          :disabled="!name.trim()"
          @click="createFirstVersion"
        >
          {{ t('workbench.createDrawing') }}
        </el-button>
      </template>
    </el-dialog>

    <Teleport v-if="status" to="body">
      <div class="drawing-state sheet" role="alert">
        <p>{{ t('workbench.' + status) }}</p>
        <el-button v-if="status === 'firstDrawing'" type="primary" @click="openCreateDialog">
          {{ t('workbench.newDrawing') }}
        </el-button>
        <el-button
          v-else
          type="primary"
          plain
          @click="router.push({ path: '/scripts', query: { project_id: projectId?.toString() } })"
        >
          {{ t('workbench.backScript') }}
        </el-button>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.drawing-coordinator {
  display: none;
}

.drawing-coordinator__hint {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.drawing-state {
  position: fixed;
  top: 34%;
  left: 50%;
  z-index: 30;
  transform: translateX(-50%);
  width: min(420px, calc(100vw - 32px));
  padding: 24px 28px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-lg);
  background: var(--c-surface);
  box-shadow: var(--shadow-overlay);
  text-align: center;
  font-size: 14px;
  color: var(--c-ink-primary);
}

.drawing-state p {
  margin: 0 0 16px;
  line-height: 1.6;
}
</style>
