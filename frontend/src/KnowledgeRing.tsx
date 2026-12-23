import { useEffect, useRef, useState } from "react";
import * as THREE from "three";

import type { RingCounts } from "./types";

interface VaultCategory {
  key: keyof RingCounts;
  label: string;
  note: string;
  color: number;
  angle: number;
}

const CATEGORIES: VaultCategory[] = [
  {
    key: "seed",
    label: "Seed",
    note: "seeded baseline",
    color: 0x1f7a5c,
    angle: (135 * Math.PI) / 180,
  },
  {
    key: "auto",
    label: "Auto",
    note: "auto-added, source-checked",
    color: 0x0369a1,
    angle: (45 * Math.PI) / 180,
  },
  {
    key: "pending",
    label: "Pending",
    note: "awaiting human review",
    color: 0xb45309,
    angle: (225 * Math.PI) / 180,
  },
  {
    key: "verified",
    label: "Verified",
    note: "human-signed records",
    color: 0x1f7a5c,
    angle: (315 * Math.PI) / 180,
  },
];

const ORBIT_RADIUS = 1.34;
const ORBIT_TILT_X = 0.28;
const BASE_TILT_X = 0.08;
const CAMERA_Z = 6.9;

interface VaultPlate {
  key: keyof RingCounts;
  group: THREE.Group;
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value));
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

export default function KnowledgeRing({ counts }: { counts: RingCounts }) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [hoveredKey, setHoveredKey] = useState<keyof RingCounts | null>(null);
  const [inspectedKey, setInspectedKey] = useState<keyof RingCounts | null>(null);
  const [webglError, setWebglError] = useState(false);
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

    let width = container.clientWidth || 340;
    let height = container.clientHeight || 260;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({
        canvas,
        antialias: true,
        alpha: true,
        powerPreference: "high-performance",
      });
    } catch {
      canvas.remove();
      setWebglError(true);
      return;
    }

    setWebglError(false);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(0xe3f1f4, 0);
    renderer.setSize(width, height, false);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.04;

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0xe3f1f4);
    scene.fog = new THREE.Fog(0xe3f1f4, 8.5, 15);

    // Soft sky, sea-glass and warm-gold lighting for the lagoon canvas.
    const hemisphere = new THREE.HemisphereLight(0xf2fbff, 0x93cbd1, 1.32);
    scene.add(hemisphere);

    const ambient = new THREE.AmbientLight(0xd8eef0, 0.55);
    scene.add(ambient);

    const keyLight = new THREE.DirectionalLight(0xfff8ec, 2.12);
    keyLight.position.set(3.8, 4.4, 5.2);
    scene.add(keyLight);

    const rimLight = new THREE.DirectionalLight(0x86d2ec, 1.32);
    rimLight.position.set(-4.2, 1.8, -3.6);
    scene.add(rimLight);

    const fillLight = new THREE.DirectionalLight(0xffd9a5, 0.78);
    fillLight.position.set(-2.4, -2.8, 4.2);
    scene.add(fillLight);

    const camera = new THREE.PerspectiveCamera(
      34,
      width / Math.max(height, 1),
      0.1,
      40,
    );
    camera.position.set(0, 0.1, CAMERA_Z);
    camera.lookAt(0, 0, 0);

    const root = new THREE.Group();
    root.rotation.x = BASE_TILT_X;
    scene.add(root);

    // Shared PBR materials.
    const brassMaterial = new THREE.MeshStandardMaterial({
      color: 0x0d6274,
      metalness: 0.55,
      roughness: 0.34,
    });
    const brassDeepMaterial = new THREE.MeshStandardMaterial({
      color: 0x084c5c,
      metalness: 0.5,
      roughness: 0.4,
    });
    const slateMaterial = new THREE.MeshStandardMaterial({
      color: 0x122b34,
      metalness: 0.35,
      roughness: 0.5,
      flatShading: true,
    });
    const slateLightMaterial = new THREE.MeshStandardMaterial({
      color: 0xd08a2e,
      metalness: 0.45,
      roughness: 0.38,
      flatShading: true,
    });
    const paperMaterial = new THREE.MeshStandardMaterial({
      color: 0xfbfefd,
      metalness: 0.05,
      roughness: 0.85,
    });
    const inkMaterial = new THREE.MeshStandardMaterial({
      color: 0x4b6570,
      metalness: 0.05,
      roughness: 0.8,
    });

    // Faceted lagoon-teal and warm-gold seal centerpiece.
    const sealGroup = new THREE.Group();
    sealGroup.position.z = 0.04;
    root.add(sealGroup);

    const backPlate = new THREE.Mesh(
      new THREE.CylinderGeometry(0.67, 0.72, 0.16, 8),
      slateMaterial,
    );
    backPlate.rotation.x = Math.PI / 2;
    backPlate.position.z = -0.06;
    sealGroup.add(backPlate);

    const outerCollar = new THREE.Mesh(
      new THREE.TorusGeometry(0.63, 0.034, 8, 8),
      brassDeepMaterial,
    );
    outerCollar.position.z = 0.05;
    sealGroup.add(outerCollar);

    const innerCollar = new THREE.Mesh(
      new THREE.TorusGeometry(0.45, 0.028, 8, 32),
      brassMaterial,
    );
    innerCollar.position.z = 0.12;
    sealGroup.add(innerCollar);

    const coreSeal = new THREE.Mesh(
      new THREE.IcosahedronGeometry(0.4, 0),
      brassMaterial,
    );
    coreSeal.position.z = 0.13;
    sealGroup.add(coreSeal);

    const coreInset = new THREE.Mesh(
      new THREE.OctahedronGeometry(0.17, 0),
      slateLightMaterial,
    );
    coreInset.position.z = 0.43;
    sealGroup.add(coreInset);

    const embossBarTop = new THREE.Mesh(
      new THREE.BoxGeometry(0.3, 0.026, 0.035),
      slateMaterial,
    );
    embossBarTop.position.set(0, 0.12, 0.56);
    sealGroup.add(embossBarTop);

    const embossBarBottom = new THREE.Mesh(
      new THREE.BoxGeometry(0.22, 0.026, 0.035),
      slateMaterial,
    );
    embossBarBottom.position.set(0, -0.08, 0.56);
    sealGroup.add(embossBarBottom);

    // Orbital track plane.
    const orbitGroup = new THREE.Group();
    orbitGroup.rotation.x = ORBIT_TILT_X;
    root.add(orbitGroup);

    const trackMaterial = new THREE.MeshStandardMaterial({
      color: 0x0d6274,
      metalness: 0.45,
      roughness: 0.38,
      transparent: true,
      opacity: 0.45,
    });
    const outerTrack = new THREE.Mesh(
      new THREE.TorusGeometry(ORBIT_RADIUS, 0.008, 8, 128),
      trackMaterial,
    );
    orbitGroup.add(outerTrack);

    const innerTrackMaterial = new THREE.MeshStandardMaterial({
      color: 0xd08a2e,
      metalness: 0.4,
      roughness: 0.4,
      transparent: true,
      opacity: 0.3,
    });
    const innerTrack = new THREE.Mesh(
      new THREE.TorusGeometry(0.84, 0.0065, 6, 96),
      innerTrackMaterial,
    );
    orbitGroup.add(innerTrack);

    const plates: VaultPlate[] = [];
    const hitMeshes: THREE.Mesh[] = [];

    for (const category of CATEGORIES) {
      const count = safeCounts[category.key];
      const active = count > 0;

      const plateGroup = new THREE.Group();
      plateGroup.position.set(
        Math.cos(category.angle) * ORBIT_RADIUS,
        Math.sin(category.angle) * ORBIT_RADIUS,
        0.04,
      );
      plateGroup.rotation.y = Math.sin(category.angle) * -0.32;
      plateGroup.rotation.x = Math.cos(category.angle) * 0.16;

      const coverMaterial = new THREE.MeshStandardMaterial({
        color: category.color,
        metalness: active ? 0.58 : 0.35,
        roughness: 0.42,
        transparent: true,
        opacity: active ? 1 : 0.45,
      });
      const paperPlateMaterial = paperMaterial.clone();
      paperPlateMaterial.transparent = true;
      paperPlateMaterial.opacity = active ? 1 : 0.62;

      const cover = new THREE.Mesh(
        new THREE.BoxGeometry(0.44, 0.58, 0.085),
        coverMaterial,
      );
      plateGroup.add(cover);

      const spine = new THREE.Mesh(
        new THREE.BoxGeometry(0.055, 0.58, 0.095),
        brassDeepMaterial,
      );
      spine.position.x = -0.212;
      plateGroup.add(spine);

      const filingTab = new THREE.Mesh(
        new THREE.BoxGeometry(0.17, 0.09, 0.09),
        coverMaterial,
      );
      filingTab.position.set(0.1, 0.33, 0);
      plateGroup.add(filingTab);

      const paperFace = new THREE.Mesh(
        new THREE.BoxGeometry(0.31, 0.42, 0.025),
        paperPlateMaterial,
      );
      paperFace.position.set(0.01, -0.02, 0.055);
      plateGroup.add(paperFace);

      const lineWidths = [0.23, 0.2, 0.16];
      lineWidths.forEach((lineWidth, index) => {
        const ledgerLine = new THREE.Mesh(
          new THREE.BoxGeometry(lineWidth, 0.014, 0.012),
          inkMaterial,
        );
        ledgerLine.position.set(
          0.01 - (0.23 - lineWidth) / 2,
          0.09 - index * 0.08,
          0.075,
        );
        plateGroup.add(ledgerLine);
      });

      const sealTab = new THREE.Mesh(
        new THREE.BoxGeometry(0.09, 0.09, 0.03),
        brassMaterial,
      );
      sealTab.position.set(0.06, -0.2, 0.07);
      sealTab.rotation.z = Math.PI / 4;
      plateGroup.add(sealTab);

      const hitMaterial = new THREE.MeshBasicMaterial({
        transparent: true,
        opacity: 0,
        depthWrite: false,
      });
      const hitMesh = new THREE.Mesh(
        new THREE.BoxGeometry(0.64, 0.78, 0.2),
        hitMaterial,
      );
      hitMesh.position.y = 0.02;
      hitMesh.userData.vaultKey = category.key;
      plateGroup.add(hitMesh);
      hitMeshes.push(hitMesh);

      orbitGroup.add(plateGroup);
      plates.push({ key: category.key, group: plateGroup });
    }

    const raycaster = new THREE.Raycaster();
    let activeHoverKey: keyof RingCounts | null = null;
    let selectedKey: keyof RingCounts | null = null;
    let reportedHover: keyof RingCounts | null = null;
    let pointerX = 0;
    let pointerY = 0;
    let currentTiltX = BASE_TILT_X;
    let currentTiltY = 0;
    let orbitAngle = 0;

    const reportHover = (key: keyof RingCounts | null) => {
      if (reportedHover !== key) {
        reportedHover = key;
        setHoveredKey(key);
      }
    };

    const pickAt = (clientX: number, clientY: number): keyof RingCounts | null => {
      const rect = canvas.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) {
        return null;
      }
      const ndcX = ((clientX - rect.left) / rect.width) * 2 - 1;
      const ndcY = -(((clientY - rect.top) / rect.height) * 2 - 1);
      scene.updateMatrixWorld(true);
      raycaster.setFromCamera(new THREE.Vector2(ndcX, ndcY), camera);
      const hits = raycaster.intersectObjects(hitMeshes, false);
      if (hits.length > 0) {
        return (
          (hits[0].object.userData.vaultKey as keyof RingCounts | undefined) ??
          null
        );
      }
      return null;
    };

    const applyPlatePose = (angleOffset: number) => {
      for (const plate of plates) {
        const category = CATEGORIES.find((item) => item.key === plate.key);
        if (!category) {
          continue;
        }
        const angle = category.angle + angleOffset;
        plate.group.position.set(
          Math.cos(angle) * ORBIT_RADIUS,
          Math.sin(angle) * ORBIT_RADIUS,
          0.04 + Math.sin(angle * 2) * 0.05,
        );
        plate.group.rotation.y = Math.sin(angle) * -0.32;
        plate.group.rotation.x = Math.cos(angle) * 0.16;
      }
    };

    const applyScales = (immediate: boolean) => {
      for (const plate of plates) {
        const targetScale =
          activeHoverKey === plate.key
            ? 1.16
            : selectedKey === plate.key
              ? 1.09
              : 1;
        if (immediate) {
          plate.group.scale.setScalar(targetScale);
        } else {
          const current = plate.group.scale.x;
          plate.group.scale.setScalar(current + (targetScale - current) * 0.18);
        }
      }
    };

    const applyPose = () => {
      root.rotation.x = currentTiltX;
      root.rotation.y = currentTiltY;
      sealGroup.rotation.y = currentTiltY * 0.5;
      applyPlatePose(orbitAngle);
      applyScales(reducedMotion);
    };

    const renderNow = () => {
      renderer.render(scene, camera);
    };

    const handlePointerMove = (event: PointerEvent) => {
      const rect = canvas.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) {
        return;
      }
      pointerX = clamp(((event.clientX - rect.left) / rect.width) * 2 - 1, -1, 1);
      pointerY = clamp(
        -(((event.clientY - rect.top) / rect.height) * 2 - 1),
        -1,
        1,
      );
      const key = pickAt(event.clientX, event.clientY);
      activeHoverKey = key;
      reportHover(key);
      canvas.style.cursor = key ? "pointer" : "default";

      if (reducedMotion) {
        applyScales(true);
        renderNow();
      }
    };

    const handlePointerLeave = () => {
      pointerX = 0;
      pointerY = 0;
      activeHoverKey = null;
      reportHover(null);
      canvas.style.cursor = "default";
      if (reducedMotion) {
        applyScales(true);
        renderNow();
      }
    };

    const handleClick = (event: MouseEvent) => {
      const key = pickAt(event.clientX, event.clientY);
      selectedKey = key;
      setInspectedKey(key);
      if (reducedMotion) {
        applyScales(true);
        renderNow();
      }
    };

    canvas.addEventListener("pointermove", handlePointerMove);
    canvas.addEventListener("pointerleave", handlePointerLeave);
    canvas.addEventListener("click", handleClick);

    const handleResize = () => {
      const nextWidth = Math.max(1, container.clientWidth || 340);
      const nextHeight = Math.max(1, container.clientHeight || 260);
      if (nextWidth === width && nextHeight === height) {
        return;
      }
      width = nextWidth;
      height = nextHeight;
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      renderNow();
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
      applyPose();
      renderNow();
      let lastFrame = performance.now();

      const animate = (now: number) => {
        const delta = Math.min((now - lastFrame) / 1000, 0.05);
        lastFrame = now;

        orbitAngle += delta * 0.14;
        const ease = Math.min(1, delta * 4.2);
        currentTiltX += (BASE_TILT_X - pointerY * 0.18 - currentTiltX) * ease;
        currentTiltY += (pointerX * 0.28 - currentTiltY) * ease;

        applyPose();
        renderNow();
        animationId = window.requestAnimationFrame(animate);
      };

      animationId = window.requestAnimationFrame(animate);
    } else {
      applyPose();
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
      canvas.removeEventListener("click", handleClick);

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
    };
  }, [seedCount, autoCount, pendingCount, verifiedCount, reducedMotion]);

  const hoveredCategory =
    hoveredKey !== null
      ? (CATEGORIES.find((category) => category.key === hoveredKey) ?? null)
      : null;
  const inspectedCategory =
    hoveredCategory === null && inspectedKey !== null
      ? (CATEGORIES.find((category) => category.key === inspectedKey) ?? null)
      : null;
  const shownCategory = hoveredCategory ?? inspectedCategory;
  const isPinned = hoveredCategory === null && inspectedCategory !== null;

  return (
    <div className="ring-wrap">
      <div
        ref={containerRef}
        className="ring-canvas"
        role="img"
        aria-label="3D Tax Filing and Ledger Vault. Hover or click a filing plate to inspect Seed, Auto-learned, Pending review, and Human-verified records."
      >
        {webglError && (
          <div className="vault-fallback">
            <span className="vault-fallback-title">Tax Filing &amp; Ledger Vault</span>
            <span>3D preview unavailable on this device.</span>
          </div>
        )}
      </div>
      <div className="ring-tooltip" role="status" aria-live="polite">
        {shownCategory ? (
          <>
            <span className={`dot dot-${shownCategory.key}`} aria-hidden="true" />
            <span>
              <strong>{shownCategory.label}</strong>
              {" · "}
              <span className="tabular">
                {counts[shownCategory.key]}{" "}
                {counts[shownCategory.key] === 1 ? "record" : "records"}
              </span>
              {" · "}
              {shownCategory.note}
              {isPinned ? " · pinned" : ""}
            </span>
          </>
        ) : (
          <span>Hover or click a filing plate to inspect a record state.</span>
        )}
      </div>
    </div>
  );
}
