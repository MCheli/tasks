<script setup>
import { computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useAppConfigStore } from '@/stores/appConfig'
import DemoBanner from '@/components/DemoBanner.vue'
import { useUpdateCheck } from '@/composables/updateCheck'

const auth = useAuthStore()
const { updateReady, reload } = useUpdateCheck()
const appConfig = useAppConfigStore()
const route = useRoute()
// The demo's login panel explains itself; every page after it carries the banner.
const showBanner = computed(() => appConfig.demo && route.name && route.name !== 'login')
onMounted(() => auth.init())
</script>

<template>
  <div
    v-if="updateReady"
    class="bg-accent-50 border-b border-accent-200 text-indigo-900 text-xs sm:text-[13px] px-3 py-2 text-center"
    role="status"
    data-testid="update-banner"
  >
    New version available ·
    <button
      type="button"
      class="font-semibold underline underline-offset-2 hover:text-accent-700"
      @click="reload"
    >
      Refresh
    </button>
  </div>
  <DemoBanner v-if="showBanner" />
  <RouterView v-slot="{ Component }">
    <Transition
      name="fade"
      mode="out-in"
    >
      <component :is="Component" />
    </Transition>
  </RouterView>
</template>

<style>
.fade-enter-active,
.fade-leave-active {
  transition: opacity 120ms ease-out;
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>
