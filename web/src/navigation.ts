export function go(path: string) {
  const hash = `#${path}`
  if (window.location.hash !== hash) {
    window.history.pushState(null, '', hash)
    window.dispatchEvent(new HashChangeEvent('hashchange'))
  }
}

export function scenePath(scene: { scenario_id: string; id: string }) {
  return `/scenarios/${scene.scenario_id}/versions/${scene.id}`
}
