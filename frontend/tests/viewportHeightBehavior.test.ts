import assert from 'node:assert/strict'
import { installViewportHeight } from '../src/utils/viewportHeight.ts'

const properties: Record<string, string> = {}
const events = new Map<string, () => void>()
const visualEvents = new Map<string, () => void>()
const root = { style: { setProperty: (key: string, value: string) => { properties[key] = value } }, dataset: {} as Record<string, string> }
const win = {
  innerWidth: 1280,
  innerHeight: 768,
  navigator: { userAgent: 'Mozilla/5.0 (Linux; Android 8.1; Tablet) AppleWebKit/537.36 Chrome/74.0.3729.157' },
  visualViewport: { width: 1280, height: 768, offsetTop: 0,
    addEventListener: (name: string, fn: () => void) => { visualEvents.set(name, fn) },
    removeEventListener: (name: string) => { visualEvents.delete(name) },
  },
  document: { documentElement: root },
  addEventListener: (name: string, fn: () => void) => { events.set(name, fn) },
  removeEventListener: (name: string) => { events.delete(name) },
}
const stop = installViewportHeight(win)
assert.equal(properties['--app-viewport-height'], '768px')
assert.equal(root.dataset.androidViewport, 'true')
assert.equal(root.dataset.keyboardOpen, 'false')
assert.equal(root.dataset.shortViewport, 'false')
assert.equal(root.dataset.tightViewport, 'false')
win.visualViewport.height = 405
visualEvents.get('resize')!()
assert.equal(root.dataset.compactViewport, 'true')
assert.equal(root.dataset.shortViewport, 'false')
assert.equal(root.dataset.tightViewport, 'false')
win.visualViewport.height = 384
visualEvents.get('resize')!()
assert.equal(root.dataset.compactViewport, 'true')
assert.equal(root.dataset.shortViewport, 'true')
assert.equal(root.dataset.tightViewport, 'false')
assert.equal(root.dataset.keyboardOpen, 'true')
win.visualViewport.height = 250
win.visualViewport.offsetTop = 100
visualEvents.get('resize')!()
assert.equal(properties['--app-viewport-height'], '250px')
assert.equal(properties['--app-viewport-offset-top'], '100px')
assert.equal(root.dataset.compactViewport, 'true')
assert.equal(root.dataset.shortViewport, 'true')
assert.equal(root.dataset.tightViewport, 'true')
assert.equal(root.dataset.keyboardOpen, 'true')
win.visualViewport.height = 768
win.visualViewport.offsetTop = 0
visualEvents.get('resize')!()
assert.equal(root.dataset.compactViewport, 'false')
assert.equal(root.dataset.shortViewport, 'false')
assert.equal(root.dataset.tightViewport, 'false')
assert.equal(root.dataset.keyboardOpen, 'false')
// Large-density landscape viewport (e.g. d160: 1106 -> 666) is >= 500px yet still has keyboard open.
win.innerWidth = 1920
win.visualViewport.width = 1920
win.innerHeight = 1106
win.visualViewport.height = 1106
events.get('resize')!()
assert.equal(root.dataset.keyboardOpen, 'false')
win.innerHeight = 666
win.visualViewport.height = 666
events.get('resize')!()
assert.equal(root.dataset.compactViewport, 'false')
assert.equal(root.dataset.keyboardOpen, 'true')
win.innerHeight = 1106
win.visualViewport.height = 1106
events.get('resize')!()
assert.equal(root.dataset.keyboardOpen, 'false')
win.navigator.userAgent = 'Mozilla/5.0 (Macintosh; Intel Mac OS X)'
events.get('resize')!()
assert.equal(root.dataset.androidViewport, 'false')
stop()
assert.equal(events.size + visualEvents.size, 0)
