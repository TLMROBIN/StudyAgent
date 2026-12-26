import { createApp } from 'vue'
import 'element-plus/es/components/message/style/css'
import 'element-plus/es/components/message-box/style/css'
import 'katex/dist/katex.min.css'

import App from './App.vue'
import pinia from './pinia'
import { captureEntry, installIsolation } from './utils/integration'
import './styles.css'
import { installSessionLifecycle } from './utils/sessionLifecycle'
import { installViewportHeight } from './utils/viewportHeight'

async function start() {
  if (!await captureEntry()) return
  installIsolation()
  const { default: router } = await import('./router')
  const app = createApp(App)
  app.use(pinia)
  app.use(router)
  installSessionLifecycle(pinia, router)
  installViewportHeight()
  app.mount('#app')
}
void start()
