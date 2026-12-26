import assert from 'node:assert/strict'
import { renderMaterialText, renderRichText } from '../src/utils/richText.ts'

const images = [{ asset_id: 'car-1' }, { asset_id: 'plot_2' }]
const stem = '**观察** $v_0$。![题图](asset:car-1)求 $a$。'
const child = '（1）![](asset:plot_2)比较 $F=ma$。![再次引用](asset:car-1)'
assert.equal(renderMaterialText(stem, images), renderRichText('**观察** $v_0$。求 $a$。'))
assert.equal(renderMaterialText(child, images), renderRichText('（1）比较 $F=ma$。'))
assert.match(renderMaterialText(child, images), /class="katex/)
assert.equal(renderMaterialText(stem, []), renderRichText(stem))
assert.equal(renderMaterialText('![其他](asset:car-10)', images), renderRichText('![其他](asset:car-10)'))
