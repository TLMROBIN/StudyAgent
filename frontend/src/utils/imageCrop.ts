export interface CropRect {
  x: number
  y: number
  width: number
  height: number
}

export interface ImageSize {
  width: number
  height: number
}

export type CropHandle = 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w'
export type CropRotation = 0 | 90 | 180 | 270

export const MIN_PREVIEW_CROP_SIZE = 28
export const DEFAULT_CROP_INSET_RATIO = 0.04
export const DEFAULT_MAX_CROP_LONG_EDGE = 2000
export const DEFAULT_MAX_CROP_BYTES = 8 * 1024 * 1024
export const CROP_IMAGE_TOO_LARGE_MESSAGE = '图片过大，请重拍或截取题目区域'

const ROTATED_PREVIEW_MAX_LONG_EDGE = 2400
const JPEG_QUALITY_STEPS = [0.92, 0.85, 0.76] as const

export interface CropExportOptions {
  maxLongEdge?: number
  maxBytes?: number
  suffix?: string
}

export function clampCropRectToImage(rect: CropRect, image: ImageSize): CropRect {
  const maxImageWidth = Math.max(1, image.width)
  const maxImageHeight = Math.max(1, image.height)
  const x = Math.max(0, Math.min(rect.x, maxImageWidth - 1))
  const y = Math.max(0, Math.min(rect.y, maxImageHeight - 1))
  const maxWidth = Math.max(1, maxImageWidth - x)
  const maxHeight = Math.max(1, maxImageHeight - y)
  return {
    x: Math.round(x),
    y: Math.round(y),
    width: Math.round(Math.max(1, Math.min(rect.width, maxWidth))),
    height: Math.round(Math.max(1, Math.min(rect.height, maxHeight))),
  }
}

export function defaultCropRect(image: ImageSize): CropRect {
  const width = Math.max(1, Math.round(image.width))
  const height = Math.max(1, Math.round(image.height))
  if (width < 60 || height < 60) {
    return { x: 0, y: 0, width, height }
  }
  const insetX = Math.max(4, Math.round(width * DEFAULT_CROP_INSET_RATIO))
  const insetY = Math.max(4, Math.round(height * DEFAULT_CROP_INSET_RATIO))
  return clampCropRectToImage(
    {
      x: insetX,
      y: insetY,
      width: width - insetX * 2,
      height: height - insetY * 2,
    },
    { width, height },
  )
}

export function moveCropRect(
  initial: CropRect,
  deltaX: number,
  deltaY: number,
  bounds: ImageSize,
): CropRect {
  const maxImageWidth = Math.max(1, bounds.width)
  const maxImageHeight = Math.max(1, bounds.height)
  const width = Math.max(1, Math.min(initial.width, maxImageWidth))
  const height = Math.max(1, Math.min(initial.height, maxImageHeight))
  const maxX = Math.max(0, maxImageWidth - width)
  const maxY = Math.max(0, maxImageHeight - height)
  return {
    x: Math.round(Math.max(0, Math.min(initial.x + deltaX, maxX))),
    y: Math.round(Math.max(0, Math.min(initial.y + deltaY, maxY))),
    width: Math.round(width),
    height: Math.round(height),
  }
}

export function resizeCropRect(
  initial: CropRect,
  handle: CropHandle,
  deltaX: number,
  deltaY: number,
  bounds: ImageSize,
  minSize = MIN_PREVIEW_CROP_SIZE,
): CropRect {
  const maxImageWidth = Math.max(1, bounds.width)
  const maxImageHeight = Math.max(1, bounds.height)
  const minW = Math.min(Math.max(1, minSize), maxImageWidth)
  const minH = Math.min(Math.max(1, minSize), maxImageHeight)

  let left = Math.max(0, Math.min(initial.x, maxImageWidth - 1))
  let top = Math.max(0, Math.min(initial.y, maxImageHeight - 1))
  let right = Math.max(left + 1, Math.min(initial.x + initial.width, maxImageWidth))
  let bottom = Math.max(top + 1, Math.min(initial.y + initial.height, maxImageHeight))

  if (handle.includes('w')) {
    left = Math.max(0, Math.min(initial.x + deltaX, right - minW))
  }
  if (handle.includes('e')) {
    right = Math.min(maxImageWidth, Math.max(initial.x + initial.width + deltaX, left + minW))
  }
  if (handle.includes('n')) {
    top = Math.max(0, Math.min(initial.y + deltaY, bottom - minH))
  }
  if (handle.includes('s')) {
    bottom = Math.min(maxImageHeight, Math.max(initial.y + initial.height + deltaY, top + minH))
  }

  return clampCropRectToImage(
    {
      x: left,
      y: top,
      width: Math.max(minW, right - left),
      height: Math.max(minH, bottom - top),
    },
    { width: maxImageWidth, height: maxImageHeight },
  )
}

export function scaleCropRect(rect: CropRect, fromSize: ImageSize, toSize: ImageSize): CropRect {
  if (fromSize.width <= 0 || fromSize.height <= 0 || toSize.width <= 0 || toSize.height <= 0) {
    return defaultCropRect(toSize)
  }
  const scaleX = toSize.width / fromSize.width
  const scaleY = toSize.height / fromSize.height
  return clampCropRectToImage(
    {
      x: rect.x * scaleX,
      y: rect.y * scaleY,
      width: rect.width * scaleX,
      height: rect.height * scaleY,
    },
    toSize,
  )
}

export function previewRectToNaturalRect(rect: CropRect, preview: ImageSize, natural: ImageSize): CropRect {
  const scaleX = natural.width / Math.max(1, preview.width)
  const scaleY = natural.height / Math.max(1, preview.height)
  return clampCropRectToImage(
    {
      x: rect.x * scaleX,
      y: rect.y * scaleY,
      width: rect.width * scaleX,
      height: rect.height * scaleY,
    },
    natural,
  )
}

export function computeOutputDimensions(
  width: number,
  height: number,
  maxLongEdge = DEFAULT_MAX_CROP_LONG_EDGE,
): ImageSize {
  const safeWidth = Math.max(1, Math.round(width))
  const safeHeight = Math.max(1, Math.round(height))
  const longEdge = Math.max(safeWidth, safeHeight)
  if (!maxLongEdge || longEdge <= maxLongEdge) {
    return { width: safeWidth, height: safeHeight }
  }
  const scale = maxLongEdge / longEdge
  return {
    width: Math.max(1, Math.round(safeWidth * scale)),
    height: Math.max(1, Math.round(safeHeight * scale)),
  }
}

export async function createRotatedImageBlob(
  image: HTMLImageElement,
  rotation: CropRotation,
  mimeType: 'image/png' | 'image/jpeg' = 'image/jpeg',
): Promise<Blob> {
  const naturalWidth = Math.max(1, image.naturalWidth)
  const naturalHeight = Math.max(1, image.naturalHeight)
  const swapped = rotation === 90 || rotation === 270
  const targetSize = computeOutputDimensions(
    swapped ? naturalHeight : naturalWidth,
    swapped ? naturalWidth : naturalHeight,
    ROTATED_PREVIEW_MAX_LONG_EDGE,
  )
  const drawWidth = swapped ? targetSize.height : targetSize.width
  const drawHeight = swapped ? targetSize.width : targetSize.height

  const canvas = document.createElement('canvas')
  canvas.width = targetSize.width
  canvas.height = targetSize.height
  const context = canvas.getContext('2d')
  if (!context) {
    throw new Error('当前浏览器不支持图片裁剪')
  }
  context.imageSmoothingEnabled = true
  context.imageSmoothingQuality = 'high'
  if (mimeType === 'image/jpeg') {
    context.fillStyle = '#ffffff'
    context.fillRect(0, 0, canvas.width, canvas.height)
  }
  context.translate(canvas.width / 2, canvas.height / 2)
  context.rotate((rotation * Math.PI) / 180)
  context.drawImage(image, -drawWidth / 2, -drawHeight / 2, drawWidth, drawHeight)

  return canvasToBlob(canvas, mimeType, mimeType === 'image/jpeg' ? 0.94 : undefined)
}

export async function createCroppedImageFile(
  source: File,
  image: HTMLImageElement,
  cropRect: CropRect,
  options: CropExportOptions = {},
): Promise<File> {
  const maxLongEdge = options.maxLongEdge ?? DEFAULT_MAX_CROP_LONG_EDGE
  const maxBytes = options.maxBytes ?? DEFAULT_MAX_CROP_BYTES
  const suffix = options.suffix ?? 'crop'

  const safeCrop = clampCropRectToImage(cropRect, {
    width: Math.max(1, image.naturalWidth),
    height: Math.max(1, image.naturalHeight),
  })
  const outputSize = computeOutputDimensions(safeCrop.width, safeCrop.height, maxLongEdge)

  const preferPng = source.type === 'image/png'
  let mimeType: 'image/png' | 'image/jpeg' = preferPng ? 'image/png' : 'image/jpeg'
  let blob: Blob | null = null

  if (preferPng) {
    const pngCanvas = renderCropCanvas(image, safeCrop, outputSize, false)
    const pngBlob = await canvasToBlob(pngCanvas, 'image/png')
    if (pngBlob.size <= maxBytes) {
      blob = pngBlob
    } else {
      mimeType = 'image/jpeg'
    }
  }

  if (!blob) {
    const jpegCanvas = renderCropCanvas(image, safeCrop, outputSize, true)
    for (const quality of JPEG_QUALITY_STEPS) {
      const candidate = await canvasToBlob(jpegCanvas, 'image/jpeg', quality)
      blob = candidate
      if (candidate.size <= maxBytes) {
        break
      }
    }
  }

  if (!blob || blob.size > maxBytes) {
    throw new Error(CROP_IMAGE_TOO_LARGE_MESSAGE)
  }

  return new File([blob], croppedImageName(source.name, mimeType, suffix), {
    type: mimeType,
    lastModified: Date.now(),
  })
}

function renderCropCanvas(
  image: HTMLImageElement,
  cropRect: CropRect,
  outputSize: ImageSize,
  fillWhiteBackground: boolean,
): HTMLCanvasElement {
  const canvas = document.createElement('canvas')
  canvas.width = outputSize.width
  canvas.height = outputSize.height
  const context = canvas.getContext('2d')
  if (!context) {
    throw new Error('当前浏览器不支持图片裁剪')
  }
  context.imageSmoothingEnabled = true
  context.imageSmoothingQuality = 'high'
  if (fillWhiteBackground) {
    context.fillStyle = '#ffffff'
    context.fillRect(0, 0, canvas.width, canvas.height)
  }
  context.drawImage(
    image,
    cropRect.x,
    cropRect.y,
    cropRect.width,
    cropRect.height,
    0,
    0,
    outputSize.width,
    outputSize.height,
  )
  return canvas
}

function canvasToBlob(
  canvas: HTMLCanvasElement,
  mimeType: 'image/png' | 'image/jpeg',
  quality?: number,
): Promise<Blob> {
  return new Promise<Blob>((resolve, reject) => {
    canvas.toBlob((result) => {
      if (result) {
        resolve(result)
      } else {
        reject(new Error('图片裁剪失败，请重试'))
      }
    }, mimeType, quality)
  })
}

export function croppedImageName(filename: string, mimeType: string, suffix = 'crop'): string {
  const extension = mimeType === 'image/png' ? 'png' : 'jpg'
  const basename = filename.replace(/\.[^.]+$/, '') || 'question-image'
  return suffix ? `${basename}-${suffix}.${extension}` : `${basename}.${extension}`
}
