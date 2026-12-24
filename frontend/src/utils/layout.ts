import dagre from '@dagrejs/dagre'
import type { Edge, Node } from '@vue-flow/core'
import type { EdgeModel, NodeDataModel } from '../types'

export const NODE_WIDTH = 258
export const NODE_HEIGHT = 150

export function computeLayout(
  rawNodes: NodeDataModel[],
  edgePairs: EdgeModel[],
  savedPositions: Record<string, { x: number; y: number }> = {},
): { nodes: Node[]; edges: Edge[] } {
  const g = new dagre.graphlib.Graph()
  g.setGraph({
    rankdir: 'LR',
    nodesep: 40,
    ranksep: 90,
    marginx: 30,
    marginy: 30,
  })
  g.setDefaultEdgeLabel(() => ({}))

  for (const n of rawNodes) {
    g.setNode(n.node_id, { width: NODE_WIDTH, height: NODE_HEIGHT })
  }
  for (const e of edgePairs) {
    g.setEdge(e.source, e.target)
  }
  dagre.layout(g)

  const nodes: Node[] = rawNodes.map((raw) => {
    const pos = g.node(raw.node_id)
    const saved = savedPositions[raw.node_id]
    return {
      id: raw.node_id,
      type: 'agentNode',
      position: saved
        ? { x: saved.x, y: saved.y }
        : { x: pos.x - NODE_WIDTH / 2, y: pos.y - NODE_HEIGHT / 2 },
      data: { ...raw },
      sourcePosition: undefined,
      targetPosition: undefined,
    }
  })

  const edges: Edge[] = edgePairs.map((e) => ({
    id: `e-${e.source}-${e.target}`,
    source: e.source,
    target: e.target,
    type: 'default',
    animated: false,
  }))

  return { nodes, edges }
}

export function positionKey(taskId: string): string {
  return `mas_pos_v1_${taskId}`
}

export function loadSavedPositions(taskId: string): Record<string, { x: number; y: number }> {
  try {
    const raw = localStorage.getItem(positionKey(taskId))
    return raw ? JSON.parse(raw) : {}
  } catch {
    return {}
  }
}

export function savePosition(taskId: string, nodeId: string, pos: { x: number; y: number }) {
  try {
    const all = loadSavedPositions(taskId)
    all[nodeId] = { x: pos.x, y: pos.y }
    localStorage.setItem(positionKey(taskId), JSON.stringify(all))
  } catch {
    /* ignore quota errors */
  }
}

export function clearPositions(taskId: string) {
  try {
    localStorage.removeItem(positionKey(taskId))
  } catch {
    /* ignore */
  }
}

export function buildStyledEdges(rawEdges: EdgeModel[], statusById: Record<string, string>): Edge[] {
  return rawEdges.map((e) => {
    const targetSt = statusById[e.target]
    const sourceSt = statusById[e.source]
    let stroke = '#cbd5e1'
    let animated = false
    if (targetSt === 'RUNNING') {
      stroke = '#2563EB'
      animated = true
    } else if (sourceSt === 'SUCCESS' && (targetSt === 'SUCCESS' || targetSt === 'READY')) {
      stroke = '#86efac'
    } else if (targetSt === 'WAITING_HUMAN') {
      stroke = '#F59E0B'
    } else if (targetSt === 'FAILED' || sourceSt === 'FAILED') {
      stroke = '#fca5a5'
    }
    return {
      id: `e-${e.source}-${e.target}`,
      source: e.source,
      target: e.target,
      animated,
      style: { stroke, strokeWidth: animated ? 2.4 : 1.8 },
      labelBgStyle: { fill: 'transparent' },
    } as Edge
  })
}
