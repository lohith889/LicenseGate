// Keep the planner usable when an older running gateway serves only index.html.
import { readFileSync, writeFileSync } from 'node:fs'

const root = new URL('../apps/tabletonight/static/', import.meta.url)
const file = name => new URL(name, root)
const data = (name, type) => 'data:' + type + ';base64,' + readFileSync(file(name)).toString('base64')
const css = readFileSync(file('evening.css'), 'utf8').replace(
  /url\((fonts\/[\w-]+\.woff2)\)/g, (_, name) => 'url(' + data(name, 'font/woff2') + ')'
)
const html = readFileSync(file('index.html'), 'utf8')
const style = /<style id="evening">[\s\S]*?<\/style>/
const image = /<img id="skyline" src="[^"]*"/
if (!style.test(html) || !image.test(html)) throw new Error('Missing planner asset slots')
const result = html.replace(style, () => '<style id="evening">\n' + css + '\n</style>')
  .replace(image, () => '<img id="skyline" src="' + data('skyline.svg', 'image/svg+xml') + '"')
if (html !== result) writeFileSync(file('index.html'), result)
