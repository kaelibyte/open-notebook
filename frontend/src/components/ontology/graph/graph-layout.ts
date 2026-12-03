// The graph workbench's layout, as pure functions (#40).
//
// Nothing here reads the network or the DOM: the canvas receives one
// projection and computes where each node sits, so the arrangement is
// testable and the same request always draws the same picture. Three
// arrangements serve the three questions a reader asks:
//
// * `radialLayout` — a focus and its neighbours, grouped by relation, on a
//   ring around the focus. Not two columns: a requirement with thirty
//   methods stays readable when the ring grows, and the group a neighbour
//   belongs to is what places it.
// * `hierarchyLayout` — the asserted TBox, left to right by depth. A class
//   with two parents is drawn on two branches; no inferred edge is ever
//   drawn, because the server never sends one.
// * `clusterLayout` — one cluster per node kind for the overview, so a
//   reader sees what exists without a force simulation that would move on
//   every request.

import type { GraphEdge, GraphGroup, GraphNode, GraphNodeKind, GraphProjection } from '@/lib/types/ontology-graph'

/** The canvas coordinate space every layout draws into, in SVG units. */
export interface LayoutPoint {
  x: number
  y: number
}

export interface LayoutNode extends LayoutPoint {
  node: GraphNode
  /** The radius of the node's dot, scaled by its degree. */
  radius: number
  /** False when the layout could not find a place for the kind's cluster. */
  ariaLabel: string
}

export interface LayoutGroup {
  group: GraphGroup
  label: string
  /** The centre of the arc this group's neighbours sit on. */
  from: LayoutPoint
  to: LayoutPoint
}

export interface LayoutEdge {
  edge: GraphEdge
  path: string
}

export interface GraphLayout {
  width: number
  height: number
  nodes: LayoutNode[]
  edges: LayoutEdge[]
  groups: LayoutGroup[]
  /** The focus node's own place, when the view is guided. */
  centre: LayoutPoint | null
  /** True when the same projection would draw too many nodes for detail. */
  reduced: boolean
}

/** Above this many nodes the canvas draws dots and hides most labels. */
export const REDUCED_DETAIL_NODES = 600

/** How many rings the focus view uses; neighbours are spread across them. */
const MAX_RINGS = 4
const RING_GAP = 150
const RING_START = 170

function radiusOf(node: GraphNode): number {
  return Math.min(16, 7 + Math.sqrt(Math.max(node.degree, 0)) * 2)
}

function pointKey(point: LayoutPoint): string {
  return `${point.x.toFixed(2)}:${point.y.toFixed(2)}`
}

/** A deterministic order key: the server's own sort, restated here. */
export function byId(a: LayoutNode, b: LayoutNode): number {
  return a.node.id.localeCompare(b.node.id)
}

/**
 * A quadratic path from one point to another, bowed away from the centre so
 * two neighbours of one group stay apart.
 */
export function wirePath(from: LayoutPoint, to: LayoutPoint, bow = 0.12): string {
  const midX = (from.x + to.x) / 2
  const midY = (from.y + to.y) / 2
  // Bow perpendicular to the line, so the curve never crosses the label.
  const dx = to.x - from.x
  const dy = to.y - from.y
  const controlX = midX - dy * bow
  const controlY = midY + dx * bow
  return `M ${from.x.toFixed(1)} ${from.y.toFixed(1)} Q ${controlX.toFixed(1)} ${controlY.toFixed(1)} ${to.x.toFixed(1)} ${to.y.toFixed(1)}`
}

/**
 * The viewport a layout needs: every drawn node and its label, with a margin,
 * shifted into positive coordinates. The fixed sizes a layout starts from are
 * only a frame — a wide city of nodes grows it, so nothing is ever clipped out
 * of the SVG's viewBox.
 */
export function fitLayout(
  layout: Omit<GraphLayout, 'width' | 'height'>,
  margin = 96,
): GraphLayout {
  if (layout.nodes.length === 0) {
    return { ...layout, width: 760, height: 560 }
  }
  const minX = Math.min(...layout.nodes.map((node) => node.x - node.radius - margin - 60))
  const maxX = Math.max(...layout.nodes.map((node) => node.x + node.radius + margin + 60))
  const minY = Math.min(...layout.nodes.map((node) => node.y - node.radius - margin - 12))
  const maxY = Math.max(...layout.nodes.map((node) => node.y + node.radius + margin + 12))
  return {
    ...layout,
    width: Math.max(760, Math.round(maxX - minX)),
    height: Math.max(560, Math.round(maxY - minY)),
    nodes: layout.nodes.map((node) => ({ ...node, x: node.x - minX, y: node.y - minY })),
    centre: layout.centre ? { x: layout.centre.x - minX, y: layout.centre.y - minY } : null,
  }
}

function groupsOf(projection: GraphProjection): GraphGroup[] {
  return projection.groups.length > 0 ? [...projection.groups] : ['evidence', 'scope', 'references', 'statement']
}

/**
 * The focus view: the focused node at the centre, its neighbours grouped by
 * relation on arcs around it, each group's arc grown with its neighbours.
 */
export function radialLayout(projection: GraphProjection, centre: string | null): GraphLayout {
  const width = 760
  const height = 560
  const middle = { x: width / 2, y: height / 2 }
  const focusId =
    centre && projection.nodes.some((node) => node.id === centre) ? centre : null
  const centreNode = focusId ? projection.nodes.find((node) => node.id === focusId) ?? null : null
  const neighbours = projection.nodes.filter((node) => node.id !== focusId)
  const groups = groupsOf(projection)

  // Which group each neighbour is reached through. A neighbour reached by
  // two groups is drawn on the first group's arc, deterministically.
  const neighbourGroup = new Map<string, GraphGroup>()
  for (const edge of projection.edges) {
    const other = focusId && edge.from === focusId ? edge.to : focusId && edge.to === focusId ? edge.from : null
    if (other && !neighbourGroup.has(other)) {
      neighbourGroup.set(other, edge.group)
    }
  }
  const ordered = [...neighbours].sort((a, b) =>
    (neighbourGroup.get(a.id) ?? 'statement').localeCompare(neighbourGroup.get(b.id) ?? 'statement') ||
    a.id.localeCompare(b.id),
  )

  // Each group gets a share of the circle proportional to its neighbours,
  // never less than a sixth so a one-neighbour group still has an arc.
  const counts = new Map<GraphGroup, number>()
  for (const group of groups) counts.set(group, 0)
  for (const node of ordered) {
    const group = neighbourGroup.get(node.id) ?? 'statement'
    counts.set(group, (counts.get(group) ?? 0) + 1)
  }
  const present = groups.filter((group) => (counts.get(group) ?? 0) > 0)
  const shares = present.map((group) => Math.max(counts.get(group) ?? 0, 1) + 1)
  const total = shares.reduce((sum, share) => sum + share, 0) || 1
  const layoutNodes: LayoutNode[] = []
  const layoutGroups: LayoutGroup[] = []
  let angle = -Math.PI / 2
  if (centreNode) {
    layoutNodes.push({
      x: middle.x,
      y: middle.y,
      node: centreNode,
      radius: radiusOf(centreNode) + 4,
      ariaLabel: centreNode.label,
    })
  }
  for (const group of present) {
    const share = (shares[present.indexOf(group)] / total) * Math.PI * 2
    const groupStart = angle
    const members = ordered.filter((node) => (neighbourGroup.get(node.id) ?? 'statement') === group)
    const step = share / Math.max(members.length, 1)
    members.forEach((node, index) => {
      const ring = 1 + Math.floor(index / Math.max(10, Math.ceil(members.length / MAX_RINGS)))
      const radius = RING_START + (ring - 1) * RING_GAP
      const theta = angle + step * (index + 0.5)
      layoutNodes.push({
        x: middle.x + Math.cos(theta) * radius,
        y: middle.y + Math.sin(theta) * radius,
        node,
        radius: radiusOf(node),
        ariaLabel: node.label,
      })
    })
    const midAngle = groupStart + share / 2
    layoutGroups.push({
      group,
      label: group,
      from: middle,
      to: {
        x: middle.x + Math.cos(midAngle) * (RING_START + 40),
        y: middle.y + Math.sin(midAngle) * (RING_START + 40),
      },
    })
    angle += share
  }
  return fitLayout({
    nodes: centreNode ? layoutNodes : [...layoutNodes].sort(byId),
    edges: wireEdges(projection, layoutNodes),
    groups: layoutGroups,
    centre: centreNode ? middle : null,
    reduced: projection.nodes.length > REDUCED_DETAIL_NODES,
  })
}

function wireEdges(projection: GraphProjection, placed: LayoutNode[]): LayoutEdge[] {
  const points = new Map<string, LayoutPoint>()
  for (const item of placed) {
    if (!points.has(item.node.id)) points.set(item.node.id, item)
  }
  const seen = new Set<string>()
  const edges: LayoutEdge[] = []
  for (const edge of projection.edges) {
    const from = points.get(edge.from)
    const to = points.get(edge.to)
    if (!from || !to) continue
    // Two readings of one statement between the same nodes are one wire;
    // the workbench lists every reading in the details instead.
    const wire = pointKey(from) + pointKey(to)
    if (seen.has(wire)) continue
    seen.add(wire)
    edges.push({ edge, path: wirePath(from, to) })
  }
  return edges
}

/**
 * The hierarchy view: depth on the x-axis, siblings stacked on the y-axis.
 * A class with several parents is placed once, at its deepest required
 * position, so both parents' edges reach it without a second copy of it.
 */
export function hierarchyLayout(projection: GraphProjection): GraphLayout {
  const parents = new Map<string, string[]>()
  const children = new Map<string, string[]>()
  for (const edge of projection.edges) {
    if (edge.rel !== 'subClassOf') continue
    parents.set(edge.to, [...(parents.get(edge.to) ?? []), edge.from])
    children.set(edge.from, [...(children.get(edge.from) ?? []), edge.to])
  }
  const ids = projection.nodes.map((node) => node.id).sort()
  const depth = new Map<string, number>()
  const settle = (id: string, seen: Set<string>): number => {
    if (depth.has(id)) return depth.get(id) as number
    if (seen.has(id)) return 1
    seen.add(id)
    const above = parents.get(id) ?? []
    const value = above.length === 0 ? 0 : 1 + Math.max(...above.map((parent) => settle(parent, seen)))
    depth.set(id, value)
    return value
  }
  for (const id of ids) settle(id, new Set())
  const columns = new Map<number, GraphNode[]>()
  for (const node of projection.nodes) {
    const column = depth.get(node.id) ?? 0
    columns.set(column, [...(columns.get(column) ?? []), node])
  }
  // The frame the columns are laid into; ``fitLayout`` grows it to contain
  // every label.
  const tallest = Math.max(...[...columns.values()].map((column) => column.length), 1)
  const height = 120 + (tallest - 1) * 64
  const placed: LayoutNode[] = []
  for (const [column, nodes] of [...columns.entries()].sort((a, b) => a[0] - b[0])) {
    const ordered = [...nodes].sort((a, b) => a.id.localeCompare(b.id))
    const top = (height - (ordered.length - 1) * 64) / 2
    ordered.forEach((node, index) => {
      placed.push({
        x: 140 + column * 230,
        y: top + index * 64,
        node,
        radius: radiusOf(node),
        ariaLabel: node.label,
      })
    })
  }
  return fitLayout({
    nodes: placed.sort(byId),
    edges: wireEdges(projection, placed),
    groups: [],
    centre: null,
    reduced: projection.nodes.length > REDUCED_DETAIL_NODES,
  })
}

/**
 * The overview: one grid cell per node kind, kinds in a fixed order, nodes
 * inside a cell on a spiral so a dense kind stays inside its own cell.
 */
export function clusterLayout(projection: GraphProjection): GraphLayout {
  const byKind = new Map<GraphNodeKind, GraphNode[]>()
  for (const node of projection.nodes) {
    byKind.set(node.kind, [...(byKind.get(node.kind) ?? []), node])
  }
  const kinds = (Object.keys(projection.counts) as GraphNodeKind[]).filter(
    (kind) => (byKind.get(kind) ?? []).length > 0,
  )
  const columns = Math.max(Math.min(kinds.length, 4), 1)
  const cellWidth = 300
  const cellHeight = 230
  const placed: LayoutNode[] = []
  kinds.forEach((kind, index) => {
    const originX = (index % columns) * cellWidth + cellWidth / 2
    const originY = Math.floor(index / columns) * cellHeight + cellHeight / 2
    const members = [...(byKind.get(kind) ?? [])].sort((a, b) => a.id.localeCompare(b.id))
    members.forEach((node, order) => {
      const ring = Math.floor(Math.sqrt(order))
      const angle = order * 2.399963
      const radius = ring * 26
      placed.push({
        x: originX + Math.cos(angle) * radius,
        y: originY + Math.sin(angle) * radius * 0.7,
        node,
        radius: radiusOf(node),
        ariaLabel: node.label,
      })
    })
  })
  return fitLayout({
    nodes: placed.sort(byId),
    edges: wireEdges(projection, placed),
    groups: [],
    centre: null,
    reduced: projection.nodes.length > REDUCED_DETAIL_NODES,
  })
}

/** Which arrangement one view asks for. */
export function layoutFor(projection: GraphProjection, focus: string | null): GraphLayout {
  if (projection.mode === 'schema') return hierarchyLayout(projection)
  if (focus) return radialLayout(projection, focus)
  return clusterLayout(projection)
}
