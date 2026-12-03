import { describe, expect, it } from 'vitest'
import type { GraphProjection } from '@/lib/types/ontology-graph'
import {
  clusterLayout,
  hierarchyLayout,
  layoutFor,
  radialLayout,
  wirePath,
} from '@/components/ontology/graph/graph-layout'

function node(id: string, kind: GraphProjection['nodes'][number]['kind'], degree = 1) {
  return {
    id,
    kind,
    label: id,
    detail: {},
    degree,
    candidate: false,
    review_state: 'approved',
    editions: [],
    superseded: false,
    ref: {},
  }
}

function edge(from: string, to: string, rel: string, group: GraphProjection['edges'][number]['group']) {
  return {
    id: `${rel}:${from}->${to}`,
    from,
    to,
    rel,
    label: rel,
    group,
    candidate: false,
    review_state: 'approved',
    superseded: false,
    editions: [],
    evidence: [],
    locators: [],
    statement: null,
  }
}

function projection(overrides: Partial<GraphProjection> = {}): GraphProjection {
  return {
    format: 'racn-graph/1',
    corpus_id: 'ontology_corpus:c',
    snapshot_id: 'ontology_snapshot:s',
    snapshot_status: 'published',
    scope: { notebooks: ['notebook:n'], sources: 1, assets: 1, binding_generation: 1 },
    mode: 'all',
    focus: null,
    depth: null,
    query: null,
    matched: 0,
    nodes: [
      node('spec', 'specification'),
      node('r1', 'requirement', 3),
      node('r2', 'requirement', 2),
      node('m1', 'method', 1),
    ],
    edges: [
      edge('spec', 'r1', 'hasRequirement', 'evidence'),
      edge('r1', 'm1', 'verifiedBy', 'evidence'),
      edge('spec', 'r2', 'hasRequirement', 'evidence'),
    ],
    relations: {},
    groups: ['evidence', 'statement'],
    class_hierarchy: { roots: [], orphans: [], max_depth: 0, multi_parent: [] },
    counts: { specification: 1, requirement: 2, method: 1 },
    truncated: false,
    truncation: null,
    limits: { nodes: 1200, depth: 2 },
    diagnostics: {},
    ...overrides,
  }
}

describe('radial layout', () => {
  it('places the focus at the centre and every neighbour on a ring around it', () => {
    const layout = radialLayout(projection(), 'r1')

    const centre = layout.nodes.find((item) => item.node.id === 'r1')
    expect(centre).toBeDefined()
    expect(layout.centre).toEqual({ x: centre!.x, y: centre!.y })

    for (const item of layout.nodes.filter((entry) => entry.node.id !== 'r1')) {
      const distance = Math.hypot(item.x - centre!.x, item.y - centre!.y)
      expect(distance).toBeGreaterThan(100)
    }
  })

  it('groups neighbours by the relation they are reached through', () => {
    const layout = radialLayout(projection(), 'r1')

    // ``r1`` reaches both its neighbours through evidence edges; the relation
    // group the server named is what the ring is drawn in.
    expect(layout.groups.map((group) => group.group)).toEqual(['evidence', 'statement'])
  })

  it('is deterministic: the same projection draws the same places', () => {
    const first = radialLayout(projection(), 'r1')
    const second = radialLayout(projection(), 'r1')

    expect(first.nodes.map((item) => [item.node.id, item.x, item.y])).toEqual(
      second.nodes.map((item) => [item.node.id, item.x, item.y]),
    )
  })

  it('wires only edges whose both ends are drawn, once per pair', () => {
    const layout = radialLayout(projection(), 'r1')

    // Three wires: the focus to each neighbour, and the two neighbours to
    // each other because both are drawn.
    expect(layout.edges).toHaveLength(3)
  })
})

describe('hierarchy layout', () => {
  it('puts a root left of its child and shares a child between two parents', () => {
    const graph = projection({
      mode: 'schema',
      nodes: [node('a', 'class'), node('b', 'class'), node('c', 'class')],
      edges: [
        edge('a', 'c', 'subClassOf', 'schema'),
        edge('b', 'c', 'subClassOf', 'schema'),
      ],
      counts: { class: 3 },
    })

    const layout = hierarchyLayout(graph)
    const x = Object.fromEntries(layout.nodes.map((item) => [item.node.id, item.x]))

    expect(x.c).toBeGreaterThan(x.a)
    expect(x.c).toBeGreaterThan(x.b)
    expect(layout.nodes.filter((item) => item.node.id === 'c')).toHaveLength(1)
    // One wire per asserted parent, both reaching the same child node.
    expect(layout.edges).toHaveLength(2)
  })
})

describe('cluster layout', () => {
  it('keeps each kind in its own cluster and never changes between runs', () => {
    const graph = projection()

    const first = clusterLayout(graph)
    const second = clusterLayout(graph)
    const byKind = (kind: string) =>
      first.nodes.filter((item) => item.node.kind === kind).map((item) => [item.x, item.y]).sort()

    expect(byKind('requirement')).toHaveLength(2)
    expect(byKind('method')).toHaveLength(1)
    expect(first.nodes.map((item) => [item.node.id, item.x, item.y])).toEqual(
      second.nodes.map((item) => [item.node.id, item.x, item.y]),
    )
  })
})

describe('layoutFor', () => {
  it('draws the schema mode as a hierarchy, a focus as a ring and everything else as clusters', () => {
    expect(layoutFor(projection({ mode: 'schema' }), null).groups).toEqual([])
    expect(layoutFor(projection(), 'r1').centre).not.toBeNull()
    expect(layoutFor(projection(), null).centre).toBeNull()
  })
})

describe('wirePath', () => {
  it('starts at the source and ends at the target', () => {
    const path = wirePath({ x: 0, y: 0 }, { x: 100, y: 0 })

    expect(path.startsWith('M 0.0 0.0')).toBe(true)
    expect(path.endsWith('100.0 0.0')).toBe(true)
  })
})
