// @vitest-environment node
import { mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'
import { build } from 'vite'
import { gutsaiProfile } from '../../../../vite-plugins/gutsaiProfile'

const directories: string[] = []
afterEach(async () => {
  for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true })
})

async function fixture() {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'gutsai-profile-')))
  directories.push(root)
  await writeFile(join(root, 'index.html'), '<script type="module" src="/entry.js"></script>')
  await writeFile(join(root, 'entry.js'), 'document.body.dataset.built = "true"')
  const outDir = join(root, 'dist')
  return {
    outDir,
    build: (core: boolean) => build({
      root,
      configFile: false,
      logLevel: 'silent',
      plugins: [gutsaiProfile(core)],
      build: { outDir, emptyOutDir: true, minify: false }
    })
  }
}

describe('Core build profile marker', () => {
  it('writes the exact marker through a real Core bundle', async () => {
    const project = await fixture()
    await project.build(true)
    expect(await readFile(join(project.outDir, 'gutsai-profile'), 'utf8')).toBe('core\n')
    expect(await readFile(join(project.outDir, 'index.html'), 'utf8')).toContain('script')
  })

  it('leaves the original bundle unmarked', async () => {
    const project = await fixture()
    await project.build(false)
    await expect(readFile(join(project.outDir, 'gutsai-profile'))).rejects.toMatchObject({ code: 'ENOENT' })
  })

  it('removes a previous Core marker when rebuilding the same output as original', async () => {
    const project = await fixture()
    await project.build(true)
    await project.build(false)
    await expect(readFile(join(project.outDir, 'gutsai-profile'))).rejects.toMatchObject({ code: 'ENOENT' })
  })
})
