import { createRouter, createWebHistory } from 'vue-router'
import MainWorkspace from '../views/MainWorkspace.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'workspace', component: MainWorkspace },
    { path: '/benchmark', name: 'benchmark', component: MainWorkspace, props: { initialTab: 'benchmark' } },
  ],
})

export default router
