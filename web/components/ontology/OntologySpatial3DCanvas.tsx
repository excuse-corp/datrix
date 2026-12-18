import type { OntologyEdge, OntologyNode } from '@/utils/ontology';
import { ControlOutlined, DragOutlined, EyeOutlined, SyncOutlined } from '@ant-design/icons';
import { Popover, Slider, Switch, Tooltip } from 'antd';
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import styles from './OntologyGraphCanvas.module.css';
import {
  LAYERS,
  buildFocusSets,
  buildLayerFocusSets,
  computeLayered3DPositions,
  computeRadialEgoLayout,
  mixHex,
  nodeSearchHaystack,
  resolveEdgeColor,
  resolveNodeVisual,
  type OntologyEngineHandle,
  type OntologyGraphLayerFilter,
  type OntologyLayerKey,
  type OntologyLens,
  type OntologyThemePalette,
  type PreparedGraphData,
  type PreparedOntologyEdge,
  type PreparedOntologyNode,
  type SelectedElement,
} from './ontologyGraphModel';

const WORLD_SCALE = 0.085;
const NODE_LIFT = 1.45;

type CameraPreset = 'iso' | 'top' | 'side';

type NodeRuntime3D = {
  meta: PreparedOntologyNode;
  x2d: number;
  y2d: number;
  pos: THREE.Vector3;
  targetPos: THREE.Vector3;
  mesh: THREE.Mesh;
  material: THREE.MeshStandardMaterial;
  haloMesh: THREE.Mesh;
  haloMat: THREE.MeshBasicMaterial;
  bridgeMesh: THREE.Mesh;
  bridgeMat: THREE.MeshBasicMaterial;
  stemLine: THREE.Line;
  stemGeo: THREE.BufferGeometry;
  anchorRing: THREE.Mesh;
  anchorMat: THREE.MeshBasicMaterial;
  baseScale: number;
};

type EdgeRuntime3D = {
  meta: PreparedOntologyEdge;
  line: THREE.Line;
  geometry: THREE.BufferGeometry;
  material: THREE.LineBasicMaterial | THREE.LineDashedMaterial;
  curve: THREE.Curve<THREE.Vector3>;
  samplePoints: THREE.Vector3[];
  pulseMesh: THREE.Mesh;
  pulseMat: THREE.MeshBasicMaterial;
  phaseOffset: number;
};

type DeckRuntime3D = {
  layer: OntologyLayerKey;
  depth: number;
  label: string;
  count: number;
  group: THREE.Group;
  slabMat: THREE.MeshStandardMaterial;
  frameMat: THREE.LineBasicMaterial;
  gridMat: THREE.LineBasicMaterial;
  badgeWorldPos: THREE.Vector3;
};

type Props = {
  data: PreparedGraphData;
  palette: OntologyThemePalette;
  lens: OntologyLens;
  graphLayer: OntologyGraphLayerFilter;
  onGraphLayerChange: (layer: OntologyGraphLayerFilter) => void;
  searchQuery: string;
  selected?: SelectedElement;
  hovered?: SelectedElement;
  neighborhoodOnly: boolean;
  neighborhoodCenter?: string;
  onSelect: (element?: SelectedElement) => void;
  onHover: (element?: SelectedElement) => void;
  onNodeDoubleClick: (node: OntologyNode) => void;
  onPositionsDirty: (positions: Record<string, { x: number; y: number }>) => void;
};

function createUnitGeometries() {
  return {
    entity: new THREE.SphereGeometry(1, 24, 18),
    metric: new THREE.OctahedronGeometry(1.18, 0),
    scene: new THREE.BoxGeometry(1.56, 1.14, 1.56),
    rule: new THREE.ConeGeometry(1.06, 1.82, 4),
    analysis_dimension: new THREE.CylinderGeometry(1.02, 1.02, 1.02, 6),
    analysis_path: (() => {
      const geo = new THREE.OctahedronGeometry(1.02, 0);
      geo.scale(0.88, 1.38, 0.88);
      return geo;
    })(),
    analysis_rule: new THREE.CylinderGeometry(0.92, 1.12, 0.98, 6),
    halo: new THREE.TorusGeometry(1.48, 0.09, 10, 32),
    bridge: new THREE.TorusGeometry(1.82, 0.065, 10, 36),
    anchor: new THREE.RingGeometry(0.35, 0.65, 20),
    pulse: new THREE.SphereGeometry(0.32, 10, 10),
  };
}

function buildEdgeCurve(
  sourcePos: THREE.Vector3,
  targetPos: THREE.Vector3,
  edge: PreparedOntologyEdge,
): THREE.Curve<THREE.Vector3> {
  if (edge.source === edge.target) {
    const loopR = 2.6 + Math.abs(edge.curveOffset) * 0.03;
    return new THREE.CubicBezierCurve3(
      sourcePos.clone(),
      sourcePos.clone().add(new THREE.Vector3(loopR, loopR * 1.4, loopR * 0.4)),
      sourcePos.clone().add(new THREE.Vector3(-loopR, loopR * 1.4, -loopR * 0.4)),
      targetPos.clone(),
    );
  }

  const dx = targetPos.x - sourcePos.x;
  const dz = targetPos.z - sourcePos.z;
  const horizDist = Math.max(0.5, Math.hypot(dx, dz));
  const perpX = -dz / horizDist;
  const perpZ = dx / horizDist;
  const sideBow = edge.curveOffset * 0.045;

  if (edge.isCrossLayer) {
    const dy = targetPos.y - sourcePos.y;
    const bow = sideBow || (edge.raw.type === 'cross_scene_join' ? 2.4 : 1.15);
    const cp1 = new THREE.Vector3(
      sourcePos.x + dx * 0.28 + perpX * bow,
      sourcePos.y + dy * 0.12 + (dy > 0 ? 1.8 : -1.8),
      sourcePos.z + dz * 0.28 + perpZ * bow,
    );
    const cp2 = new THREE.Vector3(
      sourcePos.x + dx * 0.72 + perpX * bow,
      targetPos.y - dy * 0.12 + (dy > 0 ? -1.8 : 1.8),
      sourcePos.z + dz * 0.72 + perpZ * bow,
    );
    return new THREE.CubicBezierCurve3(sourcePos.clone(), cp1, cp2, targetPos.clone());
  }

  const lift = Math.min(4.2, 1.05 + horizDist * 0.065);
  const mid = new THREE.Vector3(
    (sourcePos.x + targetPos.x) / 2 + perpX * sideBow,
    (sourcePos.y + targetPos.y) / 2 + lift,
    (sourcePos.z + targetPos.z) / 2 + perpZ * sideBow,
  );
  return new THREE.QuadraticBezierCurve3(sourcePos.clone(), mid, targetPos.clone());
}

function buildDeckGridGeometry(width: number, depth: number, step = 4.5): THREE.BufferGeometry {
  const vertices: number[] = [];
  const halfW = width / 2;
  const halfD = depth / 2;
  for (let x = -halfW + step; x < halfW; x += step) {
    vertices.push(x, 0, -halfD, x, 0, halfD);
  }
  for (let z = -halfD + step; z < halfD; z += step) {
    vertices.push(-halfW, 0, z, halfW, 0, z);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
  return geo;
}

const OntologySpatial3DCanvas = forwardRef<OntologyEngineHandle, Props>(function OntologySpatial3DCanvas(
  {
    data,
    palette,
    lens,
    graphLayer,
    onGraphLayerChange,
    searchQuery,
    selected,
    hovered,
    neighborhoodOnly,
    neighborhoodCenter,
    onSelect,
    onHover,
    onNodeDoubleClick,
    onPositionsDirty,
  },
  ref,
) {
  const hostRef = useRef<HTMLDivElement>(null);
  const webglMountRef = useRef<HTMLDivElement>(null);
  const labelOverlayRef = useRef<HTMLDivElement>(null);
  const deckBadgeOverlayRef = useRef<HTMLDivElement>(null);

  const [cameraPreset, setCameraPreset] = useState<CameraPreset>('iso');
  const [layerSpacing, setLayerSpacing] = useState(14);
  const [autoRotate, setAutoRotate] = useState(false);
  const [dragNodesMode, setDragNodesMode] = useState(false);
  const [flowParticles, setFlowParticles] = useState(true);
  const [showDeckGrid, setShowDeckGrid] = useState(true);
  const [webglError, setWebglError] = useState(false);

  const sceneRef = useRef<THREE.Scene | null>(null);
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null);
  const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
  const controlsRef = useRef<OrbitControls | null>(null);
  const graphGroupRef = useRef<THREE.Group | null>(null);
  const decksGroupRef = useRef<THREE.Group | null>(null);
  const egoRingsGroupRef = useRef<THREE.Group | null>(null);
  const pillarsGroupRef = useRef<THREE.Group | null>(null);
  const lightsRef = useRef<{
    hemi: THREE.HemisphereLight;
    key: THREE.DirectionalLight;
    rim: THREE.DirectionalLight;
  } | null>(null);
  const unitGeosRef = useRef<ReturnType<typeof createUnitGeometries> | null>(null);

  const nodeRuntimesRef = useRef<Map<string, NodeRuntime3D>>(new Map());
  const edgeRuntimesRef = useRef<EdgeRuntime3D[]>([]);
  const deckRuntimesRef = useRef<DeckRuntime3D[]>([]);
  const labelElementsRef = useRef<Map<string, HTMLDivElement>>(new Map());
  const deckBadgeElementsRef = useRef<Map<OntologyLayerKey, HTMLButtonElement>>(new Map());
  const layout2DRef = useRef<Record<string, { x: number; y: number }>>({});

  const cameraFlightRef = useRef<{
    active: boolean;
    targetPos: THREE.Vector3;
    targetLook: THREE.Vector3;
  }>({
    active: false,
    targetPos: new THREE.Vector3(38, 34, 48),
    targetLook: new THREE.Vector3(0, 0, 0),
  });

  const drag3DRef = useRef<{
    active: boolean;
    node?: NodeRuntime3D;
    plane: THREE.Plane;
    startClientX: number;
    startClientY: number;
    moved: boolean;
  }>({
    active: false,
    plane: new THREE.Plane(new THREE.Vector3(0, 1, 0), 0),
    startClientX: 0,
    startClientY: 0,
    moved: false,
  });

  const latestRef = useRef({
    data,
    palette,
    lens,
    graphLayer,
    searchQuery,
    selected,
    hovered,
    neighborhoodOnly,
    neighborhoodCenter,
    layerSpacing,
    autoRotate,
    dragNodesMode,
    flowParticles,
    showDeckGrid,
  });
  latestRef.current = {
    data,
    palette,
    lens,
    graphLayer,
    searchQuery,
    selected,
    hovered,
    neighborhoodOnly,
    neighborhoodCenter,
    layerSpacing,
    autoRotate,
    dragNodesMode,
    flowParticles,
    showDeckGrid,
  };

  const focusSets = useMemo(() => buildFocusSets(hovered ?? selected, data.edges), [data.edges, hovered, selected]);
  const layerFocusSets = useMemo(
    () => buildLayerFocusSets(graphLayer, data.nodes, data.edges),
    [data.edges, data.nodes, graphLayer],
  );
  const focusSetsRef = useRef({ focusSets, layerFocusSets });
  focusSetsRef.current = { focusSets, layerFocusSets };

  const deckYForDepth = useCallback((depth: number, spacing: number) => (1 - depth) * spacing, []);

  const flyCameraTo = useCallback((pos: THREE.Vector3, look: THREE.Vector3) => {
    cameraFlightRef.current = {
      active: true,
      targetPos: pos.clone(),
      targetLook: look.clone(),
    };
  }, []);

  const computeSceneBounds = useCallback(() => {
    const box = new THREE.Box3();
    nodeRuntimesRef.current.forEach(rt => {
      box.expandByPoint(rt.targetPos);
    });
    if (box.isEmpty()) {
      box.set(new THREE.Vector3(-18, -14, -14), new THREE.Vector3(18, 14, 14));
    }
    const center = new THREE.Vector3();
    const size = new THREE.Vector3();
    box.getCenter(center);
    box.getSize(size);
    const radius = Math.max(18, Math.hypot(size.x, size.y, size.z) * 0.62);
    return { center, size, radius };
  }, []);

  const applyCameraPreset = useCallback(
    (preset: CameraPreset) => {
      setCameraPreset(preset);
      const { center, radius } = computeSceneBounds();
      const dist = radius * 1.95;
      if (preset === 'top') {
        flyCameraTo(new THREE.Vector3(center.x, center.y + dist * 1.18, center.z + 4), center);
      } else if (preset === 'side') {
        flyCameraTo(new THREE.Vector3(center.x, center.y + 4, center.z + dist * 1.18), center);
      } else {
        flyCameraTo(new THREE.Vector3(center.x + dist * 0.66, center.y + dist * 0.56, center.z + dist * 0.78), center);
      }
    },
    [computeSceneBounds, flyCameraTo],
  );

  const fitView = useCallback(() => {
    applyCameraPreset(cameraPreset);
  }, [applyCameraPreset, cameraPreset]);

  const focusNode = useCallback(
    (nodeId: string) => {
      const rt = nodeRuntimesRef.current.get(nodeId);
      if (!rt) return;
      const offset = new THREE.Vector3(14, 12, 18);
      flyCameraTo(rt.targetPos.clone().add(offset), rt.targetPos.clone());
    },
    [flyCameraTo],
  );

  const focusEdge = useCallback(
    (edgeId: string) => {
      const rt = edgeRuntimesRef.current.find(e => e.meta.id === edgeId);
      if (!rt) return;
      const mid = rt.curve.getPoint(0.5);
      flyCameraTo(mid.clone().add(new THREE.Vector3(16, 13, 20)), mid);
    },
    [flyCameraTo],
  );

  const getPositions = useCallback(() => {
    const out: Record<string, { x: number; y: number }> = {};
    nodeRuntimesRef.current.forEach((rt, id) => {
      out[id] = { x: Math.round(rt.x2d * 10) / 10, y: Math.round(rt.y2d * 10) / 10 };
    });
    return out;
  }, []);

  const rebuildSceneGraph = useCallback(
    (forceAutoLayout = false) => {
      const graphGroup = graphGroupRef.current;
      const decksGroup = decksGroupRef.current;
      const egoRingsGroup = egoRingsGroupRef.current;
      const pillarsGroup = pillarsGroupRef.current;
      const unitGeos = unitGeosRef.current;
      const labelOverlay = labelOverlayRef.current;
      const deckBadgeOverlay = deckBadgeOverlayRef.current;
      if (!graphGroup || !decksGroup || !egoRingsGroup || !pillarsGroup || !unitGeos) return;

      const {
        data: currentData,
        palette: pal,
        lens: currentLens,
        neighborhoodOnly: isRadial,
        neighborhoodCenter: egoId,
        layerSpacing: spacing,
        showDeckGrid: deckGridVisible,
      } = latestRef.current;

      // Clear previous dynamic children & dispose per-instance geometries/materials
      nodeRuntimesRef.current.forEach(rt => {
        rt.material.dispose();
        rt.haloMat.dispose();
        rt.bridgeMat.dispose();
        rt.stemGeo.dispose();
        (rt.stemLine.material as THREE.Material).dispose();
        rt.anchorMat.dispose();
      });
      edgeRuntimesRef.current.forEach(rt => {
        rt.geometry.dispose();
        rt.material.dispose();
        rt.pulseMat.dispose();
      });
      deckRuntimesRef.current.forEach(rt => {
        rt.group.traverse(obj => {
          if ((obj as THREE.Mesh).geometry) (obj as THREE.Mesh).geometry.dispose();
        });
        rt.slabMat.dispose();
        rt.frameMat.dispose();
        rt.gridMat.dispose();
      });
      egoRingsGroup.traverse(obj => {
        if ((obj as THREE.Mesh).geometry) (obj as THREE.Mesh).geometry.dispose();
        if ((obj as THREE.Mesh).material) {
          const mat = (obj as THREE.Mesh).material;
          if (Array.isArray(mat)) mat.forEach(m => m.dispose());
          else mat.dispose();
        }
      });
      pillarsGroup.traverse(obj => {
        if ((obj as THREE.Line).geometry) (obj as THREE.Line).geometry.dispose();
        if ((obj as THREE.Line).material) {
          const mat = (obj as THREE.Line).material;
          if (Array.isArray(mat)) mat.forEach(m => m.dispose());
          else mat.dispose();
        }
      });

      graphGroup.clear();
      decksGroup.clear();
      egoRingsGroup.clear();
      pillarsGroup.clear();
      nodeRuntimesRef.current.clear();
      edgeRuntimesRef.current = [];
      deckRuntimesRef.current = [];

      if (labelOverlay) labelOverlay.innerHTML = '';
      if (deckBadgeOverlay) deckBadgeOverlay.innerHTML = '';
      labelElementsRef.current.clear();
      deckBadgeElementsRef.current.clear();

      if (!currentData.nodes.length) return;

      // Compute 2D deck coordinates (respecting saved positions unless reset requested)
      const autoPositions = computeLayered3DPositions(currentData.nodes, currentData.edges);
      const radialResult =
        isRadial && egoId ? computeRadialEgoLayout(egoId, currentData.nodes, currentData.edges) : undefined;

      const coords2D: Record<string, { x: number; y: number }> = {};
      currentData.nodes.forEach(node => {
        if (!forceAutoLayout && node.savedPos) {
          coords2D[node.id] = { ...node.savedPos };
        } else if (!forceAutoLayout && layout2DRef.current[node.id]) {
          coords2D[node.id] = { ...layout2DRef.current[node.id] };
        } else {
          coords2D[node.id] = autoPositions[node.id] ?? { x: 0, y: 0 };
        }
      });
      layout2DRef.current = coords2D;

      // Build Node 3D meshes
      currentData.nodes.forEach(node => {
        const visual = resolveNodeVisual(node, currentLens, pal);
        const raw2d = coords2D[node.id] ?? { x: 0, y: 0 };

        let targetX = raw2d.x * WORLD_SCALE;
        let targetZ = raw2d.y * WORLD_SCALE;
        let deckY = deckYForDepth(node.layerIndex, spacing);
        let targetY = deckY + NODE_LIFT;

        if (isRadial && egoId && radialResult?.positions[node.id]) {
          const rp = radialResult.positions[node.id];
          targetX = rp.x * WORLD_SCALE;
          targetZ = rp.y * WORLD_SCALE;
          // Gentle elevation stratification inside 3D radial ego constellation
          targetY = node.id === egoId ? 0.6 : (1 - node.layerIndex) * 2.6;
          deckY = targetY - NODE_LIFT;
        }

        const baseScale =
          (node.isSatellite
            ? Math.max(0.46, Math.min(0.72, node.radius * 0.072))
            : Math.max(0.78, Math.min(1.42, node.radius * 0.078))) * (isRadial && node.id === egoId ? 1.28 : 1);
        const geo = unitGeos[node.raw.type] ?? unitGeos.entity;
        const material = new THREE.MeshStandardMaterial({
          color: new THREE.Color(visual.fill),
          emissive: new THREE.Color(visual.fill),
          emissiveIntensity: pal.isDark ? (node.isSatellite ? 0.12 : 0.18) : 0.05,
          roughness: pal.isDark ? 0.36 : 0.42,
          metalness: pal.isDark ? 0.16 : 0.08,
          transparent: true,
          opacity: 1,
        });

        const mesh = new THREE.Mesh(geo, material);
        mesh.position.set(targetX, targetY, targetZ);
        mesh.scale.setScalar(baseScale);
        mesh.userData = { nodeId: node.id };
        graphGroup.add(mesh);

        // Focus / hover / governance halo ring
        const haloMat = new THREE.MeshBasicMaterial({
          color: new THREE.Color(pal.focus),
          transparent: true,
          opacity: 0,
        });
        const haloMesh = new THREE.Mesh(unitGeos.halo, haloMat);
        haloMesh.rotation.x = Math.PI / 2;
        haloMesh.position.copy(mesh.position);
        haloMesh.scale.setScalar(baseScale);
        graphGroup.add(haloMesh);

        // Multi-scene bridge tilted orbital ring
        const bridgeMat = new THREE.MeshBasicMaterial({
          color: new THREE.Color(pal.bridgeAccent),
          transparent: true,
          opacity: visual.bridgeHalo ? 0.85 : 0,
        });
        const bridgeMesh = new THREE.Mesh(unitGeos.bridge, bridgeMat);
        bridgeMesh.rotation.set(Math.PI / 3, 0.3, 0.2);
        bridgeMesh.position.copy(mesh.position);
        bridgeMesh.scale.setScalar(baseScale);
        bridgeMesh.visible = visual.bridgeHalo;
        graphGroup.add(bridgeMesh);

        // Vertical pedestal stem + contact anchor ring on glass deck
        const stemGeo = new THREE.BufferGeometry().setFromPoints([
          new THREE.Vector3(targetX, targetY - baseScale * 0.8, targetZ),
          new THREE.Vector3(targetX, deckY + 0.22, targetZ),
        ]);
        const stemMat = new THREE.LineBasicMaterial({
          color: new THREE.Color(visual.fill),
          transparent: true,
          opacity: isRadial ? 0 : pal.isDark ? 0.42 : 0.32,
        });
        const stemLine = new THREE.Line(stemGeo, stemMat);
        stemLine.visible = !isRadial;
        graphGroup.add(stemLine);

        const anchorMat = new THREE.MeshBasicMaterial({
          color: new THREE.Color(visual.fill),
          side: THREE.DoubleSide,
          transparent: true,
          opacity: isRadial ? 0 : pal.isDark ? 0.55 : 0.42,
        });
        const anchorRing = new THREE.Mesh(unitGeos.anchor, anchorMat);
        anchorRing.rotation.x = -Math.PI / 2;
        anchorRing.position.set(targetX, deckY + 0.22, targetZ);
        anchorRing.scale.setScalar(baseScale * 0.9);
        anchorRing.visible = !isRadial;
        graphGroup.add(anchorRing);

        nodeRuntimesRef.current.set(node.id, {
          meta: node,
          x2d: raw2d.x,
          y2d: raw2d.y,
          pos: new THREE.Vector3(targetX, targetY, targetZ),
          targetPos: new THREE.Vector3(targetX, targetY, targetZ),
          mesh,
          material,
          haloMesh,
          haloMat,
          bridgeMesh,
          bridgeMat,
          stemLine,
          stemGeo,
          anchorRing,
          anchorMat,
          baseScale,
        });

        // Create crisp projected HTML label element
        if (labelOverlay) {
          const el = document.createElement('div');
          el.className = styles.label3dPill;
          el.textContent = node.label.length > 22 ? `${node.label.slice(0, 21)}…` : node.label;
          el.style.opacity = '0';
          labelOverlay.appendChild(el);
          labelElementsRef.current.set(node.id, el);
        }
      });

      // Build 3 Floating Architectural Glass Decks (in layered overview mode) OR 3D Radial Ego Rings
      if (isRadial && egoId && radialResult) {
        radialResult.rings.forEach((ring, idx) => {
          const ringR = ring.radius * WORLD_SCALE;
          const torusGeo = new THREE.TorusGeometry(ringR, 0.06, 8, 96);
          const torusMat = new THREE.MeshBasicMaterial({
            color: new THREE.Color(pal.focus),
            transparent: true,
            opacity: pal.isDark ? 0.36 - idx * 0.08 : 0.28 - idx * 0.06,
          });
          const torus = new THREE.Mesh(torusGeo, torusMat);
          torus.rotation.x = Math.PI / 2;
          torus.position.y = -0.2 - idx * 0.35;
          egoRingsGroup.add(torus);
        });
      } else {
        // Compute unified horizontal footprint across all nodes so the 3 decks form a cohesive architectural stack
        let minX = Infinity;
        let maxX = -Infinity;
        let minZ = Infinity;
        let maxZ = -Infinity;
        nodeRuntimesRef.current.forEach(rt => {
          minX = Math.min(minX, rt.targetPos.x);
          maxX = Math.max(maxX, rt.targetPos.x);
          minZ = Math.min(minZ, rt.targetPos.z);
          maxZ = Math.max(maxZ, rt.targetPos.z);
        });
        if (!Number.isFinite(minX)) {
          minX = -14;
          maxX = 14;
          minZ = -10;
          maxZ = 10;
        }
        const centerX = (minX + maxX) / 2;
        const centerZ = (minZ + maxZ) / 2;
        const deckW = Math.max(32, maxX - minX + 14);
        const deckD = Math.max(24, maxZ - minZ + 12);

        const activeDecks: DeckRuntime3D[] = [];
        LAYERS.forEach(layerDef => {
          const count = currentData.nodes.filter(n => n.layer === layerDef.value).length;
          if (!count) return;
          const deckY = deckYForDepth(layerDef.depth, spacing);
          const accent = pal.layerAccents[layerDef.value];
          const group = new THREE.Group();
          group.position.set(centerX, deckY, centerZ);

          // Translucent architectural glass slab
          const slabGeo = new THREE.BoxGeometry(deckW, 0.32, deckD);
          const slabMat = new THREE.MeshStandardMaterial({
            color: new THREE.Color(pal.isDark ? mixHex('#1a1d26', accent, 0.14) : mixHex('#ffffff', accent, 0.08)),
            emissive: new THREE.Color(accent),
            emissiveIntensity: pal.isDark ? 0.04 : 0.01,
            roughness: 0.3,
            metalness: 0.06,
            transparent: true,
            opacity: pal.isDark ? 0.17 : 0.36,
            depthWrite: false,
          });
          const slab = new THREE.Mesh(slabGeo, slabMat);
          group.add(slab);

          // Restrained luminous edge wireframe
          const edgesGeo = new THREE.EdgesGeometry(slabGeo);
          const frameMat = new THREE.LineBasicMaterial({
            color: new THREE.Color(accent),
            transparent: true,
            opacity: pal.isDark ? 0.44 : 0.4,
          });
          const frame = new THREE.LineSegments(edgesGeo, frameMat);
          group.add(frame);

          // Subtle internal deck grid
          const gridGeo = buildDeckGridGeometry(deckW - 0.8, deckD - 0.8, 5);
          const gridMat = new THREE.LineBasicMaterial({
            color: new THREE.Color(accent),
            transparent: true,
            opacity: deckGridVisible ? (pal.isDark ? 0.09 : 0.1) : 0,
          });
          const grid = new THREE.LineSegments(gridGeo, gridMat);
          grid.position.y = 0.18;
          group.add(grid);

          decksGroup.add(group);

          const badgeWorldPos = new THREE.Vector3(centerX - deckW / 2 + 1.2, deckY + 0.6, centerZ + deckD / 2 - 0.4);
          activeDecks.push({
            layer: layerDef.value,
            depth: layerDef.depth,
            label: layerDef.label,
            count,
            group,
            slabMat,
            frameMat,
            gridMat,
            badgeWorldPos,
          });

          if (deckBadgeOverlay) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = styles.deck3dBadge;
            btn.dataset.layer = layerDef.value;
            btn.innerHTML = `<i style="background:${accent}"></i><span>${layerDef.label}</span><b>${count}</b>`;
            btn.onclick = () => {
              const curr = latestRef.current.graphLayer;
              onGraphLayerChange(curr === layerDef.value ? 'all' : layerDef.value);
            };
            deckBadgeOverlay.appendChild(btn);
            deckBadgeElementsRef.current.set(layerDef.value, btn);
          }
        });

        deckRuntimesRef.current = activeDecks;

        // 4 subtle vertical corner struts connecting top & bottom decks
        if (activeDecks.length >= 2) {
          const topY = activeDecks[0].group.position.y;
          const botY = activeDecks[activeDecks.length - 1].group.position.y;
          const corners = [
            [-deckW / 2, -deckD / 2],
            [deckW / 2, -deckD / 2],
            [deckW / 2, deckD / 2],
            [-deckW / 2, deckD / 2],
          ];
          const pillarVerts: number[] = [];
          corners.forEach(([ox, oz]) => {
            pillarVerts.push(centerX + ox, topY, centerZ + oz, centerX + ox, botY, centerZ + oz);
          });
          const pillarGeo = new THREE.BufferGeometry();
          pillarGeo.setAttribute('position', new THREE.Float32BufferAttribute(pillarVerts, 3));
          const pillarMat = new THREE.LineBasicMaterial({
            color: new THREE.Color(pal.isDark ? '#6c7a96' : '#8cb3a6'),
            transparent: true,
            opacity: pal.isDark ? 0.24 : 0.28,
          });
          pillarsGroup.add(new THREE.LineSegments(pillarGeo, pillarMat));
        }
      }

      // Build 3D Edges (intra-layer gentle curves & cross-layer sweeping 3D Bezier arcs)
      currentData.edges.forEach((edge, idx) => {
        const src = nodeRuntimesRef.current.get(edge.source);
        const tgt = nodeRuntimesRef.current.get(edge.target);
        if (!src || !tgt) return;

        const color = resolveEdgeColor(edge, currentLens, pal);
        const curve = buildEdgeCurve(src.targetPos, tgt.targetPos, edge);
        const samplePoints = curve.getPoints(edge.isCrossLayer ? 26 : 16);
        const geometry = new THREE.BufferGeometry().setFromPoints(samplePoints);

        let material: THREE.LineBasicMaterial | THREE.LineDashedMaterial;
        if (edge.lineStyle === 'dotted' || edge.lineStyle === 'dashed') {
          material = new THREE.LineDashedMaterial({
            color: new THREE.Color(color),
            dashSize: edge.lineStyle === 'dotted' ? 0.55 : 1.35,
            gapSize: edge.lineStyle === 'dotted' ? 0.65 : 0.75,
            transparent: true,
            opacity: edge.isCrossLayer ? 0.58 : 0.45,
          });
        } else {
          material = new THREE.LineBasicMaterial({
            color: new THREE.Color(color),
            transparent: true,
            opacity: edge.isCrossLayer ? 0.62 : 0.48,
          });
        }

        const line = new THREE.Line(geometry, material);
        if (edge.lineStyle !== 'solid') line.computeLineDistances();
        graphGroup.add(line);

        // Directional flowing light bead
        const pulseMat = new THREE.MeshBasicMaterial({
          color: new THREE.Color(mixHex(color, '#ffffff', 0.45)),
          transparent: true,
          opacity: 0.95,
        });
        const pulseMesh = new THREE.Mesh(unitGeos.pulse, pulseMat);
        pulseMesh.visible = false;
        graphGroup.add(pulseMesh);

        edgeRuntimesRef.current.push({
          meta: edge,
          line,
          geometry,
          material,
          curve,
          samplePoints,
          pulseMesh,
          pulseMat,
          phaseOffset: (idx * 0.19) % 1,
        });
      });
    },
    [deckYForDepth, onGraphLayerChange],
  );

  const resetAutoLayout = useCallback(() => {
    layout2DRef.current = {};
    rebuildSceneGraph(true);
    onPositionsDirty(getPositions());
    window.setTimeout(() => applyCameraPreset(cameraPreset), 40);
  }, [applyCameraPreset, cameraPreset, getPositions, onPositionsDirty, rebuildSceneGraph]);

  useImperativeHandle(
    ref,
    () => ({
      fitView,
      focusNode,
      focusEdge,
      resetAutoLayout,
      getPositions,
    }),
    [fitView, focusEdge, focusNode, getPositions, resetAutoLayout],
  );

  // Initialize Three.js WebGL renderer, camera, lighting, OrbitControls, ResizeObserver & animation loop
  useEffect(() => {
    const mount = webglMountRef.current;
    const host = hostRef.current;
    if (!mount || !host) return;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' });
    } catch {
      setWebglError(true);
      return;
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    const rect = host.getBoundingClientRect();
    renderer.setSize(Math.max(1, rect.width), Math.max(1, rect.height));
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.08;
    mount.innerHTML = '';
    mount.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(42, Math.max(1, rect.width) / Math.max(1, rect.height), 0.2, 600);
    camera.position.set(42, 34, 50);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.rotateSpeed = 0.78;
    controls.zoomSpeed = 0.95;
    controls.panSpeed = 0.8;
    controls.minDistance = 12;
    controls.maxDistance = 220;
    controls.maxPolarAngle = Math.PI * 0.94;
    controls.autoRotateSpeed = 0.75;

    // Cancel programmatic camera flight as soon as user interacts
    const onControlStart = () => {
      cameraFlightRef.current.active = false;
    };
    controls.addEventListener('start', onControlStart);

    // Three-point architectural lighting
    const hemi = new THREE.HemisphereLight('#ffffff', '#1b2030', 0.95);
    const key = new THREE.DirectionalLight('#ffffff', 1.18);
    key.position.set(44, 68, 52);
    const rim = new THREE.DirectionalLight('#7eb4ff', 0.65);
    rim.position.set(-48, 28, -46);
    scene.add(hemi, key, rim);

    const decksGroup = new THREE.Group();
    const pillarsGroup = new THREE.Group();
    const egoRingsGroup = new THREE.Group();
    const graphGroup = new THREE.Group();
    scene.add(decksGroup, pillarsGroup, egoRingsGroup, graphGroup);

    const unitGeos = createUnitGeometries();

    sceneRef.current = scene;
    cameraRef.current = camera;
    rendererRef.current = renderer;
    controlsRef.current = controls;
    graphGroupRef.current = graphGroup;
    decksGroupRef.current = decksGroup;
    egoRingsGroupRef.current = egoRingsGroup;
    pillarsGroupRef.current = pillarsGroup;
    lightsRef.current = { hemi, key, rim };
    unitGeosRef.current = unitGeos;

    // ResizeObserver for split-mode, filter rail toggle, detail panel & fullscreen
    const resizeObserver = new ResizeObserver(entries => {
      const entry = entries[0];
      if (!entry) return;
      const w = Math.max(1, entry.contentRect.width);
      const h = Math.max(1, entry.contentRect.height);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    });
    resizeObserver.observe(host);

    // 60fps animation + projected label sync loop
    let rafId = 0;
    const startTime = performance.now();
    const projVec = new THREE.Vector3();

    const animate = (now: number) => {
      const tSec = (now - startTime) / 1000;
      const {
        palette: pal,
        lens: currentLens,
        graphLayer: currentLayer,
        searchQuery: rawQuery,
        selected: sel,
        hovered: hov,
        neighborhoodOnly: isRadial,
        neighborhoodCenter: egoId,
        autoRotate: spin,
        flowParticles: showFlow,
      } = latestRef.current;
      const { focusSets: fSets, layerFocusSets: lSets } = focusSetsRef.current;

      controls.autoRotate = spin && !drag3DRef.current.active;
      if (cameraFlightRef.current.active) {
        camera.position.lerp(cameraFlightRef.current.targetPos, 0.11);
        controls.target.lerp(cameraFlightRef.current.targetLook, 0.12);
        if (
          camera.position.distanceTo(cameraFlightRef.current.targetPos) < 0.25 &&
          controls.target.distanceTo(cameraFlightRef.current.targetLook) < 0.2
        ) {
          cameraFlightRef.current.active = false;
        }
      }
      controls.update();

      const activeFocus = hov ?? sel;
      const query = rawQuery.trim().toLowerCase();
      const searchMatches = new Set<string>();
      if (query) {
        nodeRuntimesRef.current.forEach((rt, id) => {
          if (nodeSearchHaystack(rt.meta.raw).includes(query)) searchMatches.add(id);
        });
      }

      // Update Deck highlight states & project Layer Badges
      const viewW = renderer.domElement.clientWidth || 1;
      const viewH = renderer.domElement.clientHeight || 1;
      deckRuntimesRef.current.forEach(deck => {
        const isLayerFocused = currentLayer === deck.layer;
        const isLayerDimmed = currentLayer !== 'all' && currentLayer !== deck.layer;
        deck.slabMat.opacity = isLayerFocused
          ? pal.isDark
            ? 0.28
            : 0.48
          : isLayerDimmed
            ? pal.isDark
              ? 0.06
              : 0.14
            : pal.isDark
              ? 0.17
              : 0.36;
        deck.frameMat.opacity = isLayerFocused ? 0.85 : isLayerDimmed ? 0.14 : pal.isDark ? 0.44 : 0.4;

        const badgeEl = deckBadgeElementsRef.current.get(deck.layer);
        if (badgeEl) {
          projVec.copy(deck.badgeWorldPos).project(camera);
          if (projVec.z > 1) {
            badgeEl.style.opacity = '0';
            badgeEl.style.pointerEvents = 'none';
          } else {
            const sx = (projVec.x * 0.5 + 0.5) * viewW;
            const sy = (-projVec.y * 0.5 + 0.5) * viewH;
            badgeEl.style.transform = `translate3d(${sx}px, ${sy}px, 0) translate(-10%, -50%)`;
            badgeEl.style.opacity = isLayerDimmed ? '0.42' : '1';
            badgeEl.style.pointerEvents = 'auto';
            badgeEl.dataset.focused = String(isLayerFocused);
          }
        }
      });

      // Update Node highlight / governance pulse / projected HTML labels
      const labelQueue: Array<{
        id: string;
        sx: number;
        sy: number;
        depth: number;
        priority: number;
        accent: string;
        dimmed: boolean;
      }> = [];

      nodeRuntimesRef.current.forEach((rt, id) => {
        const isSelected = sel?.kind === 'node' && sel.value.id === id;
        const isHovered = hov?.kind === 'node' && hov.value.id === id;
        const isEgoHero = isRadial && egoId === id;
        const isSearchMatch = searchMatches.has(id);
        const isHighlighted = activeFocus ? fSets.nodeIds.has(id) : currentLayer === 'all' || lSets.nodeIds.has(id);
        const isDimmed = Boolean(
          (activeFocus ? !isHighlighted : currentLayer !== 'all' && !lSets.nodeIds.has(id)) ||
            (searchMatches.size > 0 && !isSearchMatch),
        );

        const visual = resolveNodeVisual(rt.meta, currentLens, pal);
        const targetOpacity = isDimmed ? 0.18 : 1;
        rt.material.opacity += (targetOpacity - rt.material.opacity) * 0.18;
        rt.material.emissiveIntensity =
          isSelected || isHovered || isEgoHero
            ? pal.isDark
              ? 0.42
              : 0.2
            : visual.pulsePending
              ? 0.18 + 0.26 * (0.5 + 0.5 * Math.sin(tSec * 3.2 + rt.pos.x))
              : pal.isDark
                ? rt.meta.isSatellite
                  ? 0.11
                  : 0.18
                : 0.05;

        const targetScale = rt.baseScale * (isSelected || isHovered ? 1.18 : 1);
        rt.mesh.scale.lerp(new THREE.Vector3(targetScale, targetScale, targetScale), 0.18);

        // Subtle organic rotation for faceted diamond/crystal shapes
        if (rt.meta.raw.type === 'metric' || rt.meta.raw.type === 'analysis_path') {
          rt.mesh.rotation.y = tSec * 0.45 + rt.pos.x * 0.1;
        }

        // Halo ring for focus / search / governance pending
        const showHalo = isSelected || isHovered || isSearchMatch || isEgoHero || visual.pulsePending;
        rt.haloMesh.visible = showHalo;
        if (showHalo) {
          const haloColor = isSearchMatch
            ? pal.warning
            : visual.pulsePending && !isSelected && !isHovered
              ? pal.reviewPending
              : pal.focus;
          rt.haloMat.color.set(haloColor);
          const pulse = visual.pulsePending ? 1 + 0.18 * Math.sin(tSec * 3.5 + rt.pos.z) : 1;
          rt.haloMesh.scale.setScalar(targetScale * pulse);
          rt.haloMat.opacity = isDimmed ? 0.12 : visual.pulsePending ? 0.65 : 0.85;
          rt.haloMesh.lookAt(camera.position);
        }

        if (rt.bridgeMesh.visible) {
          rt.bridgeMesh.rotation.z = tSec * 0.6;
          rt.bridgeMat.opacity = isDimmed ? 0.12 : 0.85;
        }

        // Project 3D node position to 2D screen for crisp HTML label
        const el = labelElementsRef.current.get(id);
        if (el) {
          projVec.set(rt.pos.x, rt.pos.y + rt.baseScale * 1.45 + 0.6, rt.pos.z).project(camera);
          const inFront = projVec.z >= -1 && projVec.z <= 1;
          const sx = (projVec.x * 0.5 + 0.5) * viewW;
          const sy = (-projVec.y * 0.5 + 0.5) * viewH;
          const inView = inFront && sx > -80 && sx < viewW + 80 && sy > -40 && sy < viewH + 40;
          const camDist = camera.position.distanceTo(rt.pos);

          const eligible =
            inView &&
            !isDimmed &&
            (isSelected ||
              isHovered ||
              isSearchMatch ||
              isEgoHero ||
              isRadial ||
              (Boolean(activeFocus) && isHighlighted) ||
              rt.meta.raw.type === 'scene' ||
              rt.meta.degree >= 8 ||
              (nodeRuntimesRef.current.size <= 55 && camDist < 105) ||
              camDist < 58);

          if (eligible) {
            const priority =
              (isSelected || isHovered || isEgoHero ? 1000 : 0) +
              (isSearchMatch ? 800 : 0) +
              (Boolean(activeFocus) && isHighlighted ? 400 : 0) +
              (rt.meta.raw.type === 'scene' ? 200 : 0) +
              rt.meta.degree * 10 -
              camDist * 0.5;
            labelQueue.push({ id, sx, sy, depth: camDist, priority, accent: visual.fill, dimmed: isDimmed });
          } else {
            el.style.opacity = '0';
          }
        }
      });

      // Declutter projected 3D labels cleanly
      labelQueue.sort((a, b) => b.priority - a.priority);
      const placed: Array<{ x1: number; y1: number; x2: number; y2: number }> = [];
      labelQueue.forEach(item => {
        const el = labelElementsRef.current.get(item.id);
        if (!el) return;
        const approxW = Math.min(168, Math.max(54, el.textContent ? el.textContent.length * 10 + 18 : 72));
        const approxH = 22;
        const x1 = item.sx - approxW / 2;
        const y1 = item.sy - approxH;
        const x2 = x1 + approxW;
        const y2 = item.sy;
        if (item.priority < 750) {
          const hits = placed.some(b => !(x2 < b.x1 - 4 || x1 > b.x2 + 4 || y2 < b.y1 - 3 || y1 > b.y2 + 3));
          if (hits) {
            el.style.opacity = '0';
            return;
          }
        }
        placed.push({ x1, y1, x2, y2 });
        const depthScale = Math.max(0.84, Math.min(1.04, 1.12 - item.depth * 0.0024));
        el.style.transform = `translate3d(${item.sx}px, ${item.sy}px, 0) translate(-50%, -100%) scale(${depthScale.toFixed(3)})`;
        el.style.opacity = '1';
        el.style.borderColor = item.priority >= 750 ? item.accent : '';
      });

      // Update Edge opacity & Directional 3D Flow Pulses
      edgeRuntimesRef.current.forEach(rt => {
        const isHighlighted = activeFocus
          ? fSets.edgeIds.has(rt.meta.id)
          : currentLayer === 'all' || lSets.edgeIds.has(rt.meta.id);
        const isSelectedEdge = sel?.kind === 'edge' && sel.value.id === rt.meta.id;
        const isHoveredEdge = hov?.kind === 'edge' && hov.value.id === rt.meta.id;

        const targetOpacity =
          isSelectedEdge || isHoveredEdge
            ? 0.96
            : isHighlighted
              ? activeFocus
                ? 0.88
                : rt.meta.isSatelliteTether
                  ? 0.16
                  : rt.meta.isCrossLayer
                    ? 0.28
                    : 0.24
              : 0.05;
        rt.material.opacity = targetOpacity;

        const pulseActive =
          showFlow && isHighlighted && (Boolean(activeFocus) || isRadial || rt.meta.raw.type === 'cross_scene_join');

        rt.pulseMesh.visible = pulseActive;
        if (pulseActive) {
          const speed = activeFocus ? 0.48 : 0.24;
          const u = (tSec * speed + rt.phaseOffset) % 1;
          const pt = rt.curve.getPoint(u);
          rt.pulseMesh.position.copy(pt);
          const pScale = activeFocus || isSelectedEdge ? 1.15 : 0.72;
          rt.pulseMesh.scale.setScalar(pScale);
          rt.pulseMat.opacity = activeFocus ? 0.96 : 0.62;
        }
      });

      renderer.render(scene, camera);
      rafId = window.requestAnimationFrame(animate);
    };

    rafId = window.requestAnimationFrame(animate);

    return () => {
      window.cancelAnimationFrame(rafId);
      resizeObserver.disconnect();
      controls.removeEventListener('start', onControlStart);
      controls.dispose();
      Object.values(unitGeos).forEach(g => g.dispose());
      renderer.dispose();
      sceneRef.current = null;
      cameraRef.current = null;
      rendererRef.current = null;
      controlsRef.current = null;
    };
  }, []);

  // Sync WebGL lighting, scene fog, and deck/node/edge colors when theme/data/lens/spacing/radial changes
  useEffect(() => {
    const scene = sceneRef.current;
    const lights = lightsRef.current;
    if (scene && lights) {
      scene.fog = new THREE.FogExp2(palette.isDark ? '#14161b' : '#eef7f2', palette.isDark ? 0.0038 : 0.0026);
      lights.hemi.color.set(palette.isDark ? '#dbe7ff' : '#ffffff');
      lights.hemi.groundColor.set(palette.isDark ? '#181b24' : '#d2e8df');
      lights.hemi.intensity = palette.isDark ? 0.85 : 1.15;
      lights.key.intensity = palette.isDark ? 1.25 : 1.05;
      lights.rim.color.set(palette.isDark ? '#7eb4ff' : '#40b89e');
      lights.rim.intensity = palette.isDark ? 0.72 : 0.48;
    }
    rebuildSceneGraph(false);
  }, [data, palette, lens, neighborhoodOnly, neighborhoodCenter, layerSpacing, showDeckGrid, rebuildSceneGraph]);

  // Auto-frame 3D camera only when graph topology or radial neighborhood changes (preserve user orbit on lens/spacing tweaks)
  useEffect(() => {
    const timer = window.setTimeout(() => applyCameraPreset(cameraPreset), 50);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, neighborhoodOnly, neighborhoodCenter]);

  // Fly camera softly toward focused layer when user selects a single layer in the rail
  useEffect(() => {
    if (neighborhoodOnly) return;
    if (graphLayer === 'all') {
      applyCameraPreset(cameraPreset);
      return;
    }
    const deck = deckRuntimesRef.current.find(d => d.layer === graphLayer);
    if (!deck) return;
    const look = deck.group.position.clone();
    const { radius } = computeSceneBounds();
    const dist = Math.max(30, radius * 1.38);
    flyCameraTo(new THREE.Vector3(look.x + dist * 0.55, look.y + dist * 0.5, look.z + dist * 0.72), look);
  }, [applyCameraPreset, cameraPreset, computeSceneBounds, flyCameraTo, graphLayer, neighborhoodOnly]);

  // Raycast helpers for nodes + screen-projected edge proximity picking
  const pick3D = useCallback(
    (
      clientX: number,
      clientY: number,
    ): { kind: 'node'; rt: NodeRuntime3D } | { kind: 'edge'; edge: OntologyEdge } | null => {
      const renderer = rendererRef.current;
      const camera = cameraRef.current;
      if (!renderer || !camera) return null;
      const rect = renderer.domElement.getBoundingClientRect();
      const nx = ((clientX - rect.left) / rect.width) * 2 - 1;
      const ny = -((clientY - rect.top) / rect.height) * 2 + 1;

      const raycaster = new THREE.Raycaster();
      raycaster.setFromCamera(new THREE.Vector2(nx, ny), camera);
      const meshes: THREE.Object3D[] = [];
      nodeRuntimesRef.current.forEach(rt => meshes.push(rt.mesh));
      const hits = raycaster.intersectObjects(meshes, false);
      if (hits.length > 0) {
        const nodeId = hits[0].object.userData?.nodeId as string | undefined;
        const rt = nodeId ? nodeRuntimesRef.current.get(nodeId) : undefined;
        if (rt) return { kind: 'node', rt };
      }

      // Fast projected screen-space edge hit test (pixel-consistent across all 3D zoom levels)
      const px = clientX - rect.left;
      const py = clientY - rect.top;
      const tmp = new THREE.Vector3();
      let bestEdge: OntologyEdge | null = null;
      let bestDist = 9;
      for (const edgeRt of edgeRuntimesRef.current) {
        const pts = edgeRt.samplePoints;
        let prevX = 0;
        let prevY = 0;
        let hasPrev = false;
        for (let i = 0; i < pts.length; i += 2) {
          tmp.copy(pts[i]).project(camera);
          if (tmp.z > 1) {
            hasPrev = false;
            continue;
          }
          const sx = (tmp.x * 0.5 + 0.5) * rect.width;
          const sy = (-tmp.y * 0.5 + 0.5) * rect.height;
          if (hasPrev) {
            const dx = sx - prevX;
            const dy = sy - prevY;
            const lenSq = dx * dx + dy * dy;
            const t = lenSq > 0 ? Math.max(0, Math.min(1, ((px - prevX) * dx + (py - prevY) * dy) / lenSq)) : 0;
            const d = Math.hypot(px - (prevX + t * dx), py - (prevY + t * dy));
            if (d < bestDist) {
              bestDist = d;
              bestEdge = edgeRt.meta.raw;
            }
          }
          prevX = sx;
          prevY = sy;
          hasPrev = true;
        }
      }
      return bestEdge ? { kind: 'edge', edge: bestEdge } : null;
    },
    [],
  );

  // Update connected 3D curves live while dragging a node on its glass deck
  const refreshNodeEdges = useCallback((nodeId: string) => {
    edgeRuntimesRef.current.forEach(edgeRt => {
      if (edgeRt.meta.source !== nodeId && edgeRt.meta.target !== nodeId) return;
      const src = nodeRuntimesRef.current.get(edgeRt.meta.source);
      const tgt = nodeRuntimesRef.current.get(edgeRt.meta.target);
      if (!src || !tgt) return;
      const curve = buildEdgeCurve(src.pos, tgt.pos, edgeRt.meta);
      const pts = curve.getPoints(edgeRt.meta.isCrossLayer ? 26 : 16);
      edgeRt.curve = curve;
      edgeRt.samplePoints = pts;
      edgeRt.geometry.setFromPoints(pts);
      if (edgeRt.meta.lineStyle !== 'solid') edgeRt.line.computeLineDistances();
    });
  }, []);

  const handlePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    if (!webglMountRef.current?.contains(event.target as Node)) return;
    const hit = pick3D(event.clientX, event.clientY);
    const shouldDragNode = Boolean(hit?.kind === 'node' && (dragNodesMode || event.shiftKey));
    if (shouldDragNode && hit?.kind === 'node') {
      if (controlsRef.current) controlsRef.current.enabled = false;
      drag3DRef.current = {
        active: true,
        node: hit.rt,
        plane: new THREE.Plane(new THREE.Vector3(0, 1, 0), -hit.rt.pos.y),
        startClientX: event.clientX,
        startClientY: event.clientY,
        moved: false,
      };
    } else {
      drag3DRef.current = {
        active: false,
        plane: new THREE.Plane(new THREE.Vector3(0, 1, 0), 0),
        startClientX: event.clientX,
        startClientY: event.clientY,
        moved: false,
      };
    }
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const renderer = rendererRef.current;
    const camera = cameraRef.current;
    if (!renderer || !camera) return;

    if (drag3DRef.current.active && drag3DRef.current.node) {
      const rt = drag3DRef.current.node;
      const rect = renderer.domElement.getBoundingClientRect();
      const nx = ((event.clientX - rect.left) / rect.width) * 2 - 1;
      const ny = -((event.clientY - rect.top) / rect.height) * 2 + 1;
      const raycaster = new THREE.Raycaster();
      raycaster.setFromCamera(new THREE.Vector2(nx, ny), camera);
      const hitPt = new THREE.Vector3();
      if (raycaster.ray.intersectPlane(drag3DRef.current.plane, hitPt)) {
        if (
          Math.hypot(event.clientX - drag3DRef.current.startClientX, event.clientY - drag3DRef.current.startClientY) > 3
        ) {
          drag3DRef.current.moved = true;
        }
        rt.pos.x = hitPt.x;
        rt.pos.z = hitPt.z;
        rt.targetPos.x = hitPt.x;
        rt.targetPos.z = hitPt.z;
        rt.x2d = hitPt.x / WORLD_SCALE;
        rt.y2d = hitPt.z / WORLD_SCALE;
        layout2DRef.current[rt.meta.id] = { x: rt.x2d, y: rt.y2d };

        rt.mesh.position.copy(rt.pos);
        rt.haloMesh.position.copy(rt.pos);
        rt.bridgeMesh.position.copy(rt.pos);
        const deckY = deckYForDepth(rt.meta.layerIndex, latestRef.current.layerSpacing);
        rt.anchorRing.position.set(rt.pos.x, deckY + 0.22, rt.pos.z);
        rt.stemGeo.setFromPoints([
          new THREE.Vector3(rt.pos.x, rt.pos.y - rt.baseScale * 0.8, rt.pos.z),
          new THREE.Vector3(rt.pos.x, deckY + 0.22, rt.pos.z),
        ]);
        refreshNodeEdges(rt.meta.id);
      }
      return;
    }

    if (event.buttons === 0) {
      const hit = pick3D(event.clientX, event.clientY);
      renderer.domElement.style.cursor = hit ? (dragNodesMode ? 'move' : 'pointer') : 'grab';
      if (hit?.kind === 'node') {
        if (hovered?.kind !== 'node' || hovered.value.id !== hit.rt.meta.id) {
          onHover({ kind: 'node', value: hit.rt.meta.raw });
        }
      } else if (hit?.kind === 'edge') {
        if (hovered?.kind !== 'edge' || hovered.value.id !== hit.edge.id) {
          onHover({ kind: 'edge', value: hit.edge });
        }
      } else if (hovered) {
        onHover(undefined);
      }
    }
  };

  const handlePointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    const movedDist = Math.hypot(
      event.clientX - drag3DRef.current.startClientX,
      event.clientY - drag3DRef.current.startClientY,
    );
    if (drag3DRef.current.active) {
      if (controlsRef.current) controlsRef.current.enabled = true;
      if (drag3DRef.current.moved) {
        onPositionsDirty(getPositions());
      } else if (drag3DRef.current.node) {
        onSelect({ kind: 'node', value: drag3DRef.current.node.meta.raw });
      }
      drag3DRef.current.active = false;
      drag3DRef.current.node = undefined;
      return;
    }

    if (!webglMountRef.current?.contains(event.target as Node)) return;
    if (event.button === 0 && movedDist < 4) {
      const hit = pick3D(event.clientX, event.clientY);
      if (hit?.kind === 'node') {
        onSelect({ kind: 'node', value: hit.rt.meta.raw });
      } else if (hit?.kind === 'edge') {
        onSelect({ kind: 'edge', value: hit.edge });
      } else {
        onSelect(undefined);
        onHover(undefined);
      }
    }
  };

  const handleDoubleClick = (event: React.MouseEvent<HTMLDivElement>) => {
    if (!webglMountRef.current?.contains(event.target as Node)) return;
    const hit = pick3D(event.clientX, event.clientY);
    if (hit?.kind === 'node') {
      onNodeDoubleClick(hit.rt.meta.raw);
    }
  };

  const spatialSettingsPopover = (
    <div className={styles.hudPopover}>
      <div className={styles.hudPopoverRow}>
        <span>三层垂直间距</span>
        <span>{layerSpacing}</span>
      </div>
      <Slider min={8} max={24} step={1} value={layerSpacing} onChange={setLayerSpacing} />
      <div className={styles.hudPopoverSwitch}>
        <span>跨层脉冲流光</span>
        <Switch size='small' checked={flowParticles} onChange={setFlowParticles} />
      </div>
      <div className={styles.hudPopoverSwitch}>
        <span>玻璃层板网格</span>
        <Switch size='small' checked={showDeckGrid} onChange={setShowDeckGrid} />
      </div>
    </div>
  );

  if (webglError) {
    return (
      <div className={styles.engineFallback}>
        当前浏览器环境暂不支持 WebGL 3D 渲染，请切换至「重力平面」视图查看本体图谱。
      </div>
    );
  }

  return (
    <div
      ref={hostRef}
      className={styles.engineHost}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onDoubleClick={handleDoubleClick}
    >
      <div ref={webglMountRef} className={styles.webglMount} />
      <div ref={deckBadgeOverlayRef} className={styles.deckBadgeOverlay} />
      <div ref={labelOverlayRef} className={styles.label3dOverlay} aria-hidden='true' />

      {/* Bottom-Left 3D Camera & Studio HUD (Enhancement #4) */}
      <div className={styles.floatingHud}>
        <div className={styles.hudPresetGroup}>
          {(
            [
              { key: 'iso', label: '立体' },
              { key: 'top', label: '俯视' },
              { key: 'side', label: '侧视' },
            ] as const
          ).map(item => (
            <button
              key={item.key}
              type='button'
              className={`${styles.hudPresetBtn} ${cameraPreset === item.key ? styles.hudPresetBtnActive : ''}`}
              onClick={() => applyCameraPreset(item.key)}
            >
              {item.label}
            </button>
          ))}
        </div>

        <span className={styles.hudDivider} />

        <Tooltip title={autoRotate ? '停止自动环绕旋转' : '开启慢速 3D 环绕展示'}>
          <button
            type='button'
            className={`${styles.hudBtn} ${autoRotate ? styles.hudBtnActive : ''}`}
            onClick={() => setAutoRotate(prev => !prev)}
          >
            <SyncOutlined spin={autoRotate} />
            <span>环绕</span>
          </button>
        </Tooltip>

        <Tooltip
          title={
            dragNodesMode
              ? '当前：左键在层板内拖拽节点（再点切回旋转）'
              : '切换为在层板内拖拽节点（也可按住 Shift 拖拽）'
          }
        >
          <button
            type='button'
            className={`${styles.hudBtn} ${dragNodesMode ? styles.hudBtnActive : ''}`}
            onClick={() => setDragNodesMode(prev => !prev)}
          >
            <DragOutlined />
            <span>{dragNodesMode ? '拖节点中' : '拖节点'}</span>
          </button>
        </Tooltip>

        <Popover trigger='click' placement='topLeft' content={spatialSettingsPopover}>
          <button type='button' className={styles.hudBtn}>
            <ControlOutlined />
            <span>空间参数</span>
          </button>
        </Popover>
      </div>

      {/* Bottom-Right Quick Layer Elevation Focus Dock */}
      {!neighborhoodOnly && (
        <div className={styles.layerElevationDock}>
          <div className={styles.elevationTitle}>
            <EyeOutlined />
            <span>纵深聚焦</span>
          </div>
          {LAYERS.map(layerDef => {
            const active = graphLayer === layerDef.value;
            const accent = palette.layerAccents[layerDef.value];
            return (
              <button
                key={layerDef.value}
                type='button'
                className={`${styles.elevationPill} ${active ? styles.elevationPillActive : ''}`}
                onClick={() => onGraphLayerChange(active ? 'all' : layerDef.value)}
              >
                <i style={{ background: accent }} />
                <span>{layerDef.shortLabel}</span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
});

export default OntologySpatial3DCanvas;
