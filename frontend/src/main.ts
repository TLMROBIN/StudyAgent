import { createApp } from 'vue'
import 'vant/lib/index.css'
import 'katex/dist/katex.min.css'

import App from './App.vue'
import pinia from './pinia'
import { captureEntry, installIsolation } from './utils/integration'
import { installButtonRipple } from './utils/buttonRipple'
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
  installButtonRipple()
  app.mount('#app')
}
void start()
