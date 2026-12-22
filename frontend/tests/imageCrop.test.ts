import assert from 'node:assert/strict'

import {
  clampCropRectToImage,
  computeOutputDimensions,
  croppedImageName,
  defaultCropRect,
  moveCropRect,
  previewRectToNaturalRect,
  resizeCropRect,
  scaleCropRect,
} from '../src/utils/imageCrop.ts'

// Coordinate conversion & clamping
const naturalRect = previewRectToNaturalRect(
  { x: 50, y: 20, width: 200, height: 100 },
  { width: 400, height: 200 },
  { width: 800, height: 600 },
)
assert.deepEqual(naturalRect, { x: 100, y: 60, width: 400, height: 300 })

assert.deepEqual(
  clampCropRectToImage({ x: -10, y: 20, width: 900, height: 700 }, { width: 800, height: 600 }),
  { x: 0, y: 20, width: 800, height: 580 },
)

assert.deepEqual(
  clampCropRectToImage({ x: 800, y: 600, width: 20, height: 20 }, { width: 800, height: 600 }),
  { x: 799, y: 599, width: 1, height: 1 },
)

// Default crop rect leaves a modest inset so corner/edge handles are immediately clear and reachable
assert.deepEqual(
  defaultCropRect({ width: 500, height: 400 }),
  { x: 20, y: 16, width: 460, height: 368 },
)
assert.deepEqual(
  defaultCropRect({ width: 40, height: 40 }),
  { x: 0, y: 0, width: 40, height: 40 },
)

// Moving selection stays clamped inside image bounds without changing dimensions
const bounds = { width: 400, height: 300 }
const baseRect = { x: 80, y: 60, width: 160, height: 120 }
assert.deepEqual(moveCropRect(baseRect, 30, -20, bounds), { x: 110, y: 40, width: 160, height: 120 })
assert.deepEqual(moveCropRect(baseRect, 500, 500, bounds), { x: 240, y: 180, width: 160, height: 120 })
assert.deepEqual(moveCropRect(baseRect, -500, -500, bounds), { x: 0, y: 0, width: 160, height: 120 })

// Resizing from all 8 handles respects bounds and minimum size
assert.deepEqual(resizeCropRect(baseRect, 'nw', 20, 10, bounds), { x: 100, y: 70, width: 140, height: 110 })
assert.deepEqual(resizeCropRect(baseRect, 'ne', 40, -20, bounds), { x: 80, y: 40, width: 200, height: 140 })
assert.deepEqual(resizeCropRect(baseRect, 'sw', -30, 50, bounds), { x: 50, y: 60, width: 190, height: 170 })
assert.deepEqual(resizeCropRect(baseRect, 'se', -40, -30, bounds), { x: 80, y: 60, width: 120, height: 90 })
assert.deepEqual(resizeCropRect(baseRect, 'n', 99, 25, bounds), { x: 80, y: 85, width: 160, height: 95 })
assert.deepEqual(resizeCropRect(baseRect, 's', 99, 40, bounds), { x: 80, y: 60, width: 160, height: 160 })
assert.deepEqual(resizeCropRect(baseRect, 'w', -100, 99, bounds), { x: 0, y: 60, width: 240, height: 120 })
assert.deepEqual(resizeCropRect(baseRect, 'e', 200, 99, bounds), { x: 80, y: 60, width: 320, height: 120 })

// Minimum size guard prevents collapsing/inverting selection when dragged across opposite edge
const collapsedNw = resizeCropRect(baseRect, 'nw', 500, 500, bounds, 28)
assert.deepEqual(collapsedNw, { x: 212, y: 152, width: 28, height: 28 })

const collapsedSe = resizeCropRect(baseRect, 'se', -500, -500, bounds, 28)
assert.deepEqual(collapsedSe, { x: 80, y: 60, width: 28, height: 28 })

// Viewport resize scaling preserves relative selection
assert.deepEqual(
  scaleCropRect({ x: 40, y: 30, width: 200, height: 120 }, { width: 400, height: 300 }, { width: 200, height: 150 }),
  { x: 20, y: 15, width: 100, height: 60 },
)

// High-resolution photo output scaling preserves OCR clarity while capping long edge
assert.deepEqual(computeOutputDimensions(1600, 1200, 2000), { width: 1600, height: 1200 })
assert.deepEqual(computeOutputDimensions(4000, 3000, 2000), { width: 2000, height: 1500 })
assert.deepEqual(computeOutputDimensions(2500, 5000, 2000), { width: 1000, height: 2000 })

// Output filenames match MIME type strictly
assert.equal(croppedImageName('math.HEIC', 'image/jpeg'), 'math-crop.jpg')
assert.equal(croppedImageName('diagram.png', 'image/png'), 'diagram-crop.png')
assert.equal(croppedImageName('photo.webp', 'image/jpeg', 'rotated'), 'photo-rotated.jpg')
