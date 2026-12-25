import type { Plugin } from 'vite'

// Emit through Rollup so the marker and the corresponding assets share one
// build. A normal build's emptyOutDir also removes any previous Core marker.
export function gutsaiProfile(core: boolean): Plugin {
  return {
    name: 'gutsai-profile',
    apply: 'build',
    generateBundle() {
      if (core) {
        this.emitFile({ type: 'asset', fileName: 'gutsai-profile', source: 'core\n' })
      }
    }
  }
}
