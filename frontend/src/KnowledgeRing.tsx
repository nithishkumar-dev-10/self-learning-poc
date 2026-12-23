import { useEffect, useRef, useState } from "react";
import * as THREE from "three";

import type { RingCounts } from "./types";

interface RingCategory {
  key: keyof RingCounts;
  label: string;
  note: string;
  color: number;
  angle: number;
}

const CATEGORIES: RingCategory[] = [
  {
    key: "seed",
    label: "Seed",
    note: "hand-written baseline",
    color: 0x3d8b66,
    angle: (132 * Math.PI) / 180,
  },
  {
    key: "auto",
    label: "Auto",
    note: "learner-added, source-checked",
    color: 0x10261b,
    angle: (48 * Math.PI) / 180,
  },
  {
    key: "pending",
    label: "Pending",
    note: "waiting for human review",
    color: 0xb07a35,
    angle: (228 * Math.PI) / 180,
  },
  {
    key: "verified",
    label: "Verified",
    note: "human-signed facts",
    color: 0x1b7a4b,
    angle: (312 * Math.PI) / 180,
  },
];

const PAPER_COLOR = 0xf4f9f5;
const ACCENT_COLOR = 0x1b7a4b;
const INK_COLOR = 0x10261b;
const NODE_RADIUS = 1.32;
const BASE_TILT_X = 0.42;

interface RingNode {
  key: keyof RingCounts;
  group: THREE.Group;
}

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState<boolean>(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return false;
    }
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });

  useEffect(() => {
    if (typeof window.matchMedia !== "function") {
      return;
    }
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const handleChange = () => setReduced(query.matches);
    handleChange();
    query.addEventListener("change", handleChange);
    return () => query.removeEventListener("change", handleChange);
  }, []);

  return reduced;
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value));
}

export default function KnowledgeRing({ counts }: { counts: RingCounts }) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [hoveredKey, setHoveredKey] = useState<keyof RingCounts | null>(null);
  const reducedMotion = usePrefersReducedMotion();

  const seedCount = Math.max(0, Math.floor(Number(counts.seed) || 0));
  const autoCount = Math.max(0, Math.floor(Number(counts.auto) || 0));
  const pendingCount = Math.max(0, Math.floor(Number(counts.pending) || 0));
  const verifiedCount = Math.max(0, Math.floor(Number(counts.verified) || 0));

  useEffect(() => {
    const container = containerRef.current;
    if (!container) {
      return;
    }

    const safeCounts: RingCounts = {
      seed: seedCount,
      auto: autoCount,
      pending: pendingCount,
      verified: verifiedCount,
    };

    const canvas = document.createElement("canvas");
    canvas.className = "ring-canvas-element";
    canvas.setAttribute("aria-hidden", "true");
    canvas.style.display = "block";
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    canvas.style.touchAction = "pan-y";
    container.appendChild(canvas);

    let width = container.clientWidth || 280;
    let height = container.clientHeight || 190;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({
        canvas,
        antialias: true,
        alpha: true,
        powerPreference: "low-power",
      });
    } catch {
      // Keep the page usable even if WebGL is unavailable.
      canvas.remove();
      return;
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(0x000000, 0);
    renderer.setSize(width, height, false);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(34, width / Math.max(height, 1), 0.1, 30);
    camera.position.set(0, 0.16, 5.5);
    camera.lookAt(0, 0, 0);

    const tiltGroup = new THREE.Group();
    tiltGroup.rotation.x = BASE_TILT_X;
    scene.add(tiltGroup);

    const ringGroup = new THREE.Group();
    tiltGroup.add(ringGroup);

    // Soft paper disc so the ring reads as a ledger page, not a floating widget.
    const paperMaterial = new THREE.MeshBasicMaterial({
      color: 0xf7fbf8,
      transparent: true,
      opacity: 0.86,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    const paperDisc = new THREE.Mesh(new THREE.CircleGeometry(1.96, 72), paperMaterial);
    paperDisc.position.z = -0.06;
    ringGroup.add(paperDisc);

    // Outer botanical rule and inner hairline.
    const outerRingMaterial = new THREE.MeshBasicMaterial({
      color: ACCENT_COLOR,
      transparent: true,
      opacity: 0.62,
      depthWrite: false,
    });
    const outerRing = new THREE.Mesh(
      new THREE.TorusGeometry(1.7, 0.013, 6, 180),
      outerRingMaterial,
    );
    outerRing.position.z = 0.01;
    ringGroup.add(outerRing);

    const innerRingMaterial = new THREE.MeshBasicMaterial({
      color: INK_COLOR,
      transparent: true,
      opacity: 0.16,
      depthWrite: false,
    });
    const innerRing = new THREE.Mesh(
      new THREE.TorusGeometry(1.04, 0.007, 6, 150),
      innerRingMaterial,
    );
    innerRing.position.z = 0.01;
    ringGroup.add(innerRing);

    // Faint ledger rules at the center of the ring.
    const ledgerWidths = [0.86, 0.72, 0.56];
    const ledgerOpacities = [0.13, 0.1, 0.08];
    ledgerWidths.forEach((ruleWidth, index) => {
      const ruleMaterial = new THREE.MeshBasicMaterial({
        color: INK_COLOR,
        transparent: true,
        opacity: ledgerOpacities[index],
        depthWrite: false,
      });
      const rule = new THREE.Mesh(
        new THREE.PlaneGeometry(ruleWidth, 0.008),
        ruleMaterial,
      );
      rule.position.set(0, (1 - index) * 0.12, 0.02);
      ringGroup.add(rule);
    });

    // Compass ticks around the outer rule.
    const majorTickMaterial = new THREE.MeshBasicMaterial({
      color: INK_COLOR,
      transparent: true,
      opacity: 0.36,
      depthWrite: false,
    });
    const minorTickMaterial = new THREE.MeshBasicMaterial({
      color: INK_COLOR,
      transparent: true,
      opacity: 0.18,
      depthWrite: false,
    });
    const majorTickGeometry = new THREE.BoxGeometry(0.01, 0.11, 0.01);
    const minorTickGeometry = new THREE.BoxGeometry(0.01, 0.055, 0.01);
    const tickRadius = 1.85;
    for (let index = 0; index < 36; index += 1) {
      const angle = (index / 36) * Math.PI * 2;
      const isMajor = index % 9 === 0;
      const tick = new THREE.Mesh(
        isMajor ? majorTickGeometry : minorTickGeometry,
        isMajor ? majorTickMaterial : minorTickMaterial,
      );
      tick.position.set(
        Math.cos(angle) * tickRadius,
        Math.sin(angle) * tickRadius,
        0.02,
      );
      tick.rotation.z = angle - Math.PI / 2;
      ringGroup.add(tick);
    }

    const nodes: RingNode[] = [];
    const hitMeshes: THREE.Mesh[] = [];

    for (const category of CATEGORIES) {
      const count = safeCounts[category.key];
      const active = count > 0;
      const baseRadius = 0.12 + Math.min(count, 12) * 0.0065;
      const nodeGroup = new THREE.Group();
      nodeGroup.position.set(
        Math.cos(category.angle) * NODE_RADIUS,
        Math.sin(category.angle) * NODE_RADIUS,
        0.09,
      );

      const sealMaterial = new THREE.MeshBasicMaterial({
        color: category.color,
        transparent: true,
        opacity: active ? 0.96 : 0.28,
        depthWrite: active,
      });
      const seal = new THREE.Mesh(
        new THREE.CylinderGeometry(baseRadius, baseRadius, 0.06, 44),
        sealMaterial,
      );
      seal.rotation.x = Math.PI / 2;
      nodeGroup.add(seal);

      const haloMaterial = new THREE.MeshBasicMaterial({
        color: category.color,
        transparent: true,
        opacity: active ? 0.58 : 0.22,
        depthWrite: false,
      });
      const halo = new THREE.Mesh(
        new THREE.TorusGeometry(baseRadius + 0.062, 0.008, 6, 48),
        haloMaterial,
      );
      halo.position.z = 0.035;
      nodeGroup.add(halo);

      const innerMaterial = new THREE.MeshBasicMaterial({
        color: PAPER_COLOR,
        transparent: true,
        opacity: active ? 0.92 : 0.45,
        depthWrite: false,
      });
      const innerRing = new THREE.Mesh(
        new THREE.TorusGeometry(baseRadius * 0.45, 0.006, 6, 28),
        innerMaterial,
      );
      innerRing.position.z = 0.052;
      nodeGroup.add(innerRing);

      const innerDot = new THREE.Mesh(
        new THREE.CircleGeometry(baseRadius * 0.18, 20),
        innerMaterial,
      );
      innerDot.position.z = 0.05;
      nodeGroup.add(innerDot);

      const hitMaterial = new THREE.MeshBasicMaterial({
        color: 0xffffff,
        transparent: true,
        opacity: 0,
        depthWrite: false,
        side: THREE.DoubleSide,
      });
      const hitMesh = new THREE.Mesh(
        new THREE.CircleGeometry(baseRadius + 0.18, 32),
        hitMaterial,
      );
      hitMesh.position.z = 0.1;
      hitMesh.userData.ringKey = category.key;
      nodeGroup.add(hitMesh);
      hitMeshes.push(hitMesh);

      ringGroup.add(nodeGroup);
      nodes.push({ key: category.key, group: nodeGroup });
    }

    const raycaster = new THREE.Raycaster();
    const pointerNdc = new THREE.Vector2(2, 2);
    let pointerX = 0;
    let pointerY = 0;
    let currentOffsetX = 0;
    let currentOffsetY = 0;
    let idleRotation = reducedMotion ? 0 : 0.25;
    let activeHoverKey: keyof RingCounts | null = null;
    let lastReportedHover: keyof RingCounts | null = null;

    const reportHover = (key: keyof RingCounts | null) => {
      if (lastReportedHover !== key) {
        lastReportedHover = key;
        setHoveredKey(key);
      }
    };

    const applyTilt = () => {
      tiltGroup.rotation.x = BASE_TILT_X + currentOffsetX;
      tiltGroup.rotation.y = currentOffsetY;
      ringGroup.rotation.z = idleRotation;
    };

    const pickHover = () => {
      if (pointerNdc.x > 1.5 || pointerNdc.y > 1.5) {
        activeHoverKey = null;
        reportHover(null);
        canvas.style.cursor = "default";
        return;
      }

      scene.updateMatrixWorld(true);
      raycaster.setFromCamera(pointerNdc, camera);
      const hits = raycaster.intersectObjects(hitMeshes, false);
      const key =
        hits.length > 0
          ? ((hits[0].object.userData.ringKey as keyof RingCounts | undefined) ?? null)
          : null;
      activeHoverKey = key;
      reportHover(key);
      canvas.style.cursor = key ? "pointer" : "default";
    };

    const applyHoverScales = (immediate: boolean) => {
      for (const node of nodes) {
        const targetScale = activeHoverKey === node.key ? 1.34 : 1;
        if (immediate) {
          node.group.scale.setScalar(targetScale);
        } else {
          const currentScale = node.group.scale.x;
          node.group.scale.setScalar(
            currentScale + (targetScale - currentScale) * 0.16,
          );
        }
      }
    };

    const renderNow = () => {
      renderer.render(scene, camera);
    };

    const updateReducedPose = () => {
      currentOffsetX = pointerY * 0.14;
      currentOffsetY = pointerX * 0.2;
      applyTilt();
      applyHoverScales(true);
      pickHover();
      renderNow();
    };

    const handlePointerMove = (event: PointerEvent) => {
      const rect = canvas.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) {
        return;
      }
      const normalizedX = ((event.clientX - rect.left) / rect.width) * 2 - 1;
      const normalizedY = -(((event.clientY - rect.top) / rect.height) * 2 - 1);
      pointerX = clamp(normalizedX, -1, 1);
      pointerY = clamp(normalizedY, -1, 1);
      pointerNdc.set(pointerX, pointerY);

      if (reducedMotion) {
        updateReducedPose();
      }
    };

    const handlePointerLeave = () => {
      pointerX = 0;
      pointerY = 0;
      pointerNdc.set(2, 2);
      if (reducedMotion) {
        updateReducedPose();
      } else {
        activeHoverKey = null;
        reportHover(null);
        canvas.style.cursor = "default";
      }
    };

    canvas.addEventListener("pointermove", handlePointerMove);
    canvas.addEventListener("pointerleave", handlePointerLeave);

    const handleResize = () => {
      const nextWidth = Math.max(1, container.clientWidth || 280);
      const nextHeight = Math.max(1, container.clientHeight || 190);
      if (nextWidth === width && nextHeight === height) {
        return;
      }
      width = nextWidth;
      height = nextHeight;
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      if (reducedMotion) {
        renderNow();
      }
    };

    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(handleResize);
      resizeObserver.observe(container);
    } else {
      window.addEventListener("resize", handleResize);
    }

    let animationId: number | null = null;
    if (!reducedMotion) {
      applyTilt();
      let lastFrame = performance.now();

      const animate = (now: number) => {
        const delta = Math.min((now - lastFrame) / 1000, 0.05);
        lastFrame = now;

        idleRotation += delta * 0.075;
        const tiltEase = Math.min(1, delta * 5.5);
        currentOffsetX += (pointerY * 0.14 - currentOffsetX) * tiltEase;
        currentOffsetY += (pointerX * 0.2 - currentOffsetY) * tiltEase;

        applyTilt();
        pickHover();
        applyHoverScales(false);
        renderNow();
        animationId = window.requestAnimationFrame(animate);
      };

      animationId = window.requestAnimationFrame(animate);
    } else {
      applyTilt();
      applyHoverScales(true);
      pickHover();
      renderNow();
    }

    return () => {
      if (animationId !== null) {
        window.cancelAnimationFrame(animationId);
      }
      if (resizeObserver) {
        resizeObserver.disconnect();
      } else {
        window.removeEventListener("resize", handleResize);
      }
      canvas.removeEventListener("pointermove", handlePointerMove);
      canvas.removeEventListener("pointerleave", handlePointerLeave);

      const geometries = new Set<THREE.BufferGeometry>();
      const materials = new Set<THREE.Material>();
      scene.traverse((object) => {
        const mesh = object as THREE.Mesh;
        if (mesh.geometry) {
          geometries.add(mesh.geometry);
        }
        const material = mesh.material;
        if (Array.isArray(material)) {
          material.forEach((item) => materials.add(item));
        } else if (material) {
          materials.add(material);
        }
      });
      geometries.forEach((geometry) => geometry.dispose());
      materials.forEach((material) => material.dispose());
      renderer.dispose();
      renderer.forceContextLoss();
      canvas.remove();
      setHoveredKey(null);
    };
  }, [seedCount, autoCount, pendingCount, verifiedCount, reducedMotion]);

  const hoveredCategory =
    hoveredKey === null
      ? null
      : CATEGORIES.find((category) => category.key === hoveredKey) ?? null;

  return (
    <div className="ring-wrap">
      <div
        ref={containerRef}
        className="ring-canvas"
        role="img"
        aria-label="Interactive 3D knowledge ring. Move your pointer across the ring to tilt it and hover a seal to inspect Seed, Auto, Pending, and Verified counts."
      />
      <div className="ring-tooltip" role="status" aria-live="polite">
        {hoveredCategory ? (
          <>
            <span className={`dot dot-${hoveredCategory.key}`} aria-hidden="true" />
            <span>
              <strong>{hoveredCategory.label}</strong>
              {" · "}
              <span className="tabular">
                {counts[hoveredCategory.key]}{" "}
                {counts[hoveredCategory.key] === 1 ? "fact" : "facts"}
              </span>
              {" · "}
              {hoveredCategory.note}
            </span>
          </>
        ) : (
          <span>Tilt the ring with your pointer; hover a seal to read its tally.</span>
        )}
      </div>
    </div>
  );
}
