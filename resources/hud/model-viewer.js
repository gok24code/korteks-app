/* ==========================================================================
   Korteks — Zero-Dependency Offline 3D Model Viewer (model-viewer.js)
   Supports Binary/ASCII STL, OBJ, GLB (glTF 2.0), plus companion PNG/SVG.
   Lifecycle: auto-opens after modeling finishes; auto-closes on new command.
   ========================================================================== */
(() => {
  const mat4 = {
    identity() {
      return new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
    },
    multiply(a, b) {
      const out = new Float32Array(16);
      for (let c = 0; c < 4; c++) {
        for (let r = 0; r < 4; r++) {
          out[c * 4 + r] =
            a[0 * 4 + r] * b[c * 4 + 0] +
            a[1 * 4 + r] * b[c * 4 + 1] +
            a[2 * 4 + r] * b[c * 4 + 2] +
            a[3 * 4 + r] * b[c * 4 + 3];
        }
      }
      return out;
    },
    perspective(fovRad, aspect, near, far) {
      const f = 1.0 / Math.tan(fovRad * 0.5);
      const nf = 1.0 / (near - far);
      const out = new Float32Array(16);
      out[0] = f / aspect;
      out[5] = f;
      out[10] = (far + near) * nf;
      out[11] = -1;
      out[14] = (2 * far * near) * nf;
      return out;
    },
    lookAt(eye, target, up) {
      let zx = eye[0] - target[0], zy = eye[1] - target[1], zz = eye[2] - target[2];
      let zlen = Math.hypot(zx, zy, zz) || 1;
      zx /= zlen; zy /= zlen; zz /= zlen;

      let xx = up[1] * zz - up[2] * zy;
      let xy = up[2] * zx - up[0] * zz;
      let xz = up[0] * zy - up[1] * zx;
      let xlen = Math.hypot(xx, xy, xz) || 1;
      xx /= xlen; xy /= xlen; xz /= xlen;

      const yx = zy * xz - zz * xy;
      const yy = zz * xx - zx * xz;
      const yz = zx * xy - zy * xx;

      return new Float32Array([
        xx, yx, zx, 0,
        xy, yy, zy, 0,
        xz, yz, zz, 0,
        -(xx * eye[0] + xy * eye[1] + xz * eye[2]),
        -(yx * eye[0] + yy * eye[1] + yz * eye[2]),
        -(zx * eye[0] + zy * eye[1] + zz * eye[2]),
        1,
      ]);
    },
  };

  function computeFlatNormals(pos) {
    const nrm = new Float32Array(pos.length);
    for (let i = 0; i < pos.length; i += 9) {
      const ax = pos[i], ay = pos[i + 1], az = pos[i + 2];
      const bx = pos[i + 3] - ax, by = pos[i + 4] - ay, bz = pos[i + 5] - az;
      const cx = pos[i + 6] - ax, cy = pos[i + 7] - ay, cz = pos[i + 8] - az;
      let nx = by * cz - bz * cy;
      let ny = bz * cx - bx * cz;
      let nz = bx * cy - by * cx;
      const len = Math.hypot(nx, ny, nz) || 1;
      nx /= len; ny /= len; nz /= len;
      for (let k = 0; k < 3; k++) {
        nrm[i + k * 3] = nx;
        nrm[i + k * 3 + 1] = ny;
        nrm[i + k * 3 + 2] = nz;
      }
    }
    return nrm;
  }

  function parseSTL(buffer) {
    const dv = new DataView(buffer);
    const isBinary = buffer.byteLength >= 84 && (84 + dv.getUint32(80, true) * 50) === buffer.byteLength;
    let positions;
    let normals;

    if (isBinary) {
      const triCount = dv.getUint32(80, true);
      positions = new Float32Array(triCount * 9);
      normals = new Float32Array(triCount * 9);
      let off = 84;
      for (let i = 0; i < triCount; i++) {
        const nx = dv.getFloat32(off, true);
        const ny = dv.getFloat32(off + 4, true);
        const nz = dv.getFloat32(off + 8, true);
        off += 12;
        const base = i * 9;
        for (let v = 0; v < 3; v++) {
          positions[base + v * 3] = dv.getFloat32(off, true);
          positions[base + v * 3 + 1] = dv.getFloat32(off + 4, true);
          positions[base + v * 3 + 2] = dv.getFloat32(off + 8, true);
          normals[base + v * 3] = nx;
          normals[base + v * 3 + 1] = ny;
          normals[base + v * 3 + 2] = nz;
          off += 12;
        }
        off += 2;
      }
    } else {
      const text = new TextDecoder().decode(buffer);
      const posArr = [];
      const re = /vertex\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)/g;
      let m;
      while ((m = re.exec(text)) !== null) {
        posArr.push(parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3]));
      }
      positions = new Float32Array(posArr);
      normals = computeFlatNormals(positions);
    }

    // Recompute normals if binary STL had zero normals
    if (positions.length >= 9 && normals[0] === 0 && normals[1] === 0 && normals[2] === 0) {
      normals = computeFlatNormals(positions);
    }
    return { positions, normals, color: [0.36, 0.86, 0.96] };
  }

  function parseOBJ(buffer) {
    const text = new TextDecoder().decode(buffer);
    const verts = [];
    const nrms = [];
    const outPos = [];
    const outNrm = [];
    const lines = text.split(/\r?\n/);

    for (const raw of lines) {
      const line = raw.trim();
      if (!line || line.startsWith("#")) continue;
      const parts = line.split(/\s+/);
      const head = parts[0];
      if (head === "v" && parts.length >= 4) {
        verts.push(parseFloat(parts[1]), parseFloat(parts[2]), parseFloat(parts[3]));
      } else if (head === "vn" && parts.length >= 4) {
        nrms.push(parseFloat(parts[1]), parseFloat(parts[2]), parseFloat(parts[3]));
      } else if (head === "f" && parts.length >= 4) {
        const refs = parts.slice(1).map(tok => {
          const seg = tok.split("/");
          const vi = parseInt(seg[0], 10);
          const ni = seg.length >= 3 && seg[2] ? parseInt(seg[2], 10) : 0;
          return {
            vi: vi < 0 ? (verts.length / 3) + vi : vi - 1,
            ni: ni < 0 ? (nrms.length / 3) + ni : ni - 1,
          };
        });
        for (let i = 1; i < refs.length - 1; i++) {
          const tri = [refs[0], refs[i], refs[i + 1]];
          for (const r of tri) {
            outPos.push(verts[r.vi * 3] || 0, verts[r.vi * 3 + 1] || 0, verts[r.vi * 3 + 2] || 0);
            if (r.ni >= 0 && r.ni * 3 + 2 < nrms.length) {
              outNrm.push(nrms[r.ni * 3], nrms[r.ni * 3 + 1], nrms[r.ni * 3 + 2]);
            }
          }
        }
      }
    }
    const positions = new Float32Array(outPos);
    const normals = outNrm.length === outPos.length ? new Float32Array(outNrm) : computeFlatNormals(positions);
    return { positions, normals, color: [0.36, 0.86, 0.96] };
  }

  function parseGLB(buffer) {
    const dv = new DataView(buffer);
    if (buffer.byteLength < 20 || dv.getUint32(0, true) !== 0x46546C67) {
      throw new Error("Geçersiz GLB başlığı.");
    }
    let off = 12;
    let jsonChunk = null;
    let binChunk = null;
    while (off + 8 <= buffer.byteLength) {
      const len = dv.getUint32(off, true);
      const type = dv.getUint32(off + 4, true);
      off += 8;
      if (type === 0x4E4F534A) {
        jsonChunk = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, off, len)));
      } else if (type === 0x004E4942) {
        binChunk = new Uint8Array(buffer, off, len);
      }
      off += len;
    }
    if (!jsonChunk || !binChunk || !jsonChunk.meshes?.length) {
      throw new Error("GLB içinde mesh bulunamadı.");
    }

    const readAccessor = (idx) => {
      const acc = jsonChunk.accessors[idx];
      const bv = jsonChunk.bufferViews[acc.bufferView];
      const compSizes = { 5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4 };
      const typeCounts = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 };
      const count = acc.count;
      const nComp = typeCounts[acc.type] || 1;
      const compBytes = compSizes[acc.componentType] || 4;
      const byteOffset = (bv.byteOffset || 0) + (acc.byteOffset || 0);
      const stride = bv.byteStride || (nComp * compBytes);
      const view = new DataView(binChunk.buffer, binChunk.byteOffset + byteOffset, binChunk.byteLength - byteOffset);
      const out = new Float32Array(count * nComp);
      for (let i = 0; i < count; i++) {
        for (let c = 0; c < nComp; c++) {
          const p = i * stride + c * compBytes;
          if (acc.componentType === 5126) out[i * nComp + c] = view.getFloat32(p, true);
          else if (acc.componentType === 5125) out[i * nComp + c] = view.getUint32(p, true);
          else if (acc.componentType === 5123) out[i * nComp + c] = view.getUint16(p, true);
          else if (acc.componentType === 5121) out[i * nComp + c] = view.getUint8(p);
          else if (acc.componentType === 5122) out[i * nComp + c] = view.getInt16(p, true);
          else if (acc.componentType === 5120) out[i * nComp + c] = view.getInt8(p);
        }
      }
      return out;
    };

    const allPos = [];
    const allNrm = [];
    let firstColor = null;

    for (const mesh of jsonChunk.meshes) {
      for (const prim of mesh.primitives || []) {
        if (prim.attributes?.POSITION === undefined) continue;
        if (!firstColor && prim.material !== undefined) {
          const mat = jsonChunk.materials?.[prim.material];
          const bcf = mat?.pbrMetallicRoughness?.baseColorFactor;
          if (Array.isArray(bcf) && bcf.length >= 3) {
            firstColor = [bcf[0], bcf[1], bcf[2]];
          }
        }
        const pos = readAccessor(prim.attributes.POSITION);
        const nrm = prim.attributes.NORMAL !== undefined ? readAccessor(prim.attributes.NORMAL) : null;
        if (prim.indices !== undefined) {
          const idxArr = readAccessor(prim.indices);
          for (let i = 0; i + 2 < idxArr.length; i += 3) {
            const tri = [idxArr[i], idxArr[i + 1], idxArr[i + 2]];
            for (const vi of tri) {
              allPos.push(pos[vi * 3] || 0, pos[vi * 3 + 1] || 0, pos[vi * 3 + 2] || 0);
              if (nrm) allNrm.push(nrm[vi * 3] || 0, nrm[vi * 3 + 1] || 0, nrm[vi * 3 + 2] || 0);
            }
          }
        } else {
          for (let i = 0; i < pos.length; i++) allPos.push(pos[i]);
          if (nrm) for (let i = 0; i < nrm.length; i++) allNrm.push(nrm[i]);
        }
      }
    }
    const positions = new Float32Array(allPos);
    const normals = allNrm.length === allPos.length ? new Float32Array(allNrm) : computeFlatNormals(positions);
    return { positions, normals, color: firstColor || [0.36, 0.86, 0.96] };
  }

  function normalizeGeometry(geom, zUpHint = false) {
    const pos = geom.positions;
    if (!pos || pos.length < 9) throw new Error("Model geometrisi boş.");
    let minX = Infinity, minY = Infinity, minZ = Infinity;
    let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
    for (let i = 0; i < pos.length; i += 3) {
      let x = pos[i], y = pos[i + 1], z = pos[i + 2];
      if (zUpHint) {
        // Rotate CAD Z-up to viewer Y-up cleanly
        const ty = z;
        const tz = -y;
        pos[i + 1] = ty;
        pos[i + 2] = tz;
        y = ty;
        z = tz;
      }
      if (x < minX) minX = x; if (x > maxX) maxX = x;
      if (y < minY) minY = y; if (y > maxY) maxY = y;
      if (z < minZ) minZ = z; if (z > maxZ) maxZ = z;
    }
    if (zUpHint) {
      const nrm = geom.normals;
      for (let i = 0; i < nrm.length; i += 3) {
        const ty = nrm[i + 2];
        const tz = -nrm[i + 1];
        nrm[i + 1] = ty;
        nrm[i + 2] = tz;
      }
    }
    const cx = (minX + maxX) * 0.5;
    const cy = (minY + maxY) * 0.5;
    const cz = (minZ + maxZ) * 0.5;
    const sx = maxX - minX;
    const sy = maxY - minY;
    const sz = maxZ - minZ;
    const maxDim = Math.max(sx, sy, sz, 1e-5);
    const scale = 2.0 / maxDim;

    for (let i = 0; i < pos.length; i += 3) {
      pos[i] = (pos[i] - cx) * scale;
      pos[i + 1] = (pos[i + 1] - minY) * scale - (sy * scale * 0.5);
      pos[i + 2] = (pos[i + 2] - cz) * scale;
    }
    const floorY = -(sy * scale * 0.5);
    return {
      positions: pos,
      normals: geom.normals,
      color: geom.color,
      triCount: pos.length / 9,
      sizeRaw: [sx, sy, sz],
      floorY,
    };
  }

  function createShaderProgram(gl, vsSrc, fsSrc) {
    const compile = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
        throw new Error(gl.getShaderInfoLog(s) || "Shader hatası");
      }
      return s;
    };
    const p = gl.createProgram();
    gl.attachShader(p, compile(gl.VERTEX_SHADER, vsSrc));
    gl.attachShader(p, compile(gl.FRAGMENT_SHADER, fsSrc));
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
      throw new Error(gl.getProgramInfoLog(p) || "Program link hatası");
    }
    return p;
  }

  function formatBytes(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatDim(v) {
    return v >= 100 ? v.toFixed(0) : (v >= 10 ? v.toFixed(1) : v.toFixed(2));
  }

  // Adaptive low-pass filter (Casiez et al.): rock-solid when still, snappy when fast.
  class OneEuroFilter {
    constructor(minCutoff = 1.15, beta = 0.045, dCutoff = 1.0) {
      this.minCutoff = minCutoff;
      this.beta = beta;
      this.dCutoff = dCutoff;
      this.reset();
    }
    reset() {
      this.prevX = null;
      this.prevDx = 0;
      this.prevT = null;
    }
    _alpha(cutoff, dt) {
      const tau = 1.0 / (2.0 * Math.PI * cutoff);
      return 1.0 / (1.0 + tau / Math.max(0.001, dt));
    }
    filter(x, tSec) {
      if (this.prevX === null || this.prevT === null) {
        this.prevX = x;
        this.prevDx = 0;
        this.prevT = tSec;
        return x;
      }
      const dt = Math.max(0.008, Math.min(0.25, tSec - this.prevT));
      this.prevT = tSec;
      const dx = (x - this.prevX) / dt;
      const aD = this._alpha(this.dCutoff, dt);
      const edx = aD * dx + (1.0 - aD) * this.prevDx;
      this.prevDx = edx;
      const cutoff = this.minCutoff + this.beta * Math.abs(edx);
      const a = this._alpha(cutoff, dt);
      const out = a * x + (1.0 - a) * this.prevX;
      this.prevX = out;
      return out;
    }
  }

  class KorteksModelViewer {
    constructor(panelEl, options = {}) {
      this.panel = panelEl;
      this.onClose = options.onClose || (() => {});
      this.onRevise = options.onRevise || (() => {});
      this.onToast = options.onToast || (() => {});

      this.dirs = [];
      this.items = [];
      this.activeDir = "";
      this.activeIndex = -1;
      this.lastAutoBatchTs = 0;

      // Camera state with smooth inertia
      this.yaw = 0.65;
      this.pitch = 0.42;
      this.targetYaw = 0.65;
      this.targetPitch = 0.42;
      this.dist = 3.9;
      this.targetDist = 3.9;
      this.panX = 0;
      this.panY = 0;
      this.targetPanX = 0;
      this.targetPanY = 0;
      this.autoSpin = true;
      this.wireframe = false;

      // Hands-free gesture control + ON/OFF switch state
      this.gestureEnabled = false;
      this.gestureArmed = false;
      this.camStream = null;
      this.camTimer = 0;
      this.prevFrame = null;
      this.bgFrame = null;
      this.prevCentroid = null;
      this.filtX = new OneEuroFilter(1.15, 0.055, 1.0);
      this.filtY = new OneEuroFilter(1.15, 0.055, 1.0);
      this.angVelYaw = 0;
      this.angVelPitch = 0;
      this.dwellStart = 0;
      this.lastZoneHitAt = 0;
      this.lostFrames = 0;
      this.switchCooldownUntil = 0;
      this.swipeCooldownUntil = 0;
      this.camCanvas = document.createElement("canvas");
      this.camCanvas.width = 96;
      this.camCanvas.height = 72;
      this.camCtx = this.camCanvas.getContext("2d", { willReadFrequently: true });

      // 2D image preview zoom/pan
      this.imgZoom = 1;
      this.imgPanX = 0;
      this.imgPanY = 0;

      this.gl = null;
      this.meshCount = 0;
      this.gridCount = 0;
      this.floorY = -0.6;
      this.modelColor = [0.36, 0.86, 0.96];
      this.isImageMode = false;
      this.rafId = 0;

      this._buildDOM();
      this._initGL();
      this._bindEvents();
      this._startLoop();
    }

    _buildDOM() {
      this.panel.innerHTML = `
        <div class="sheet-head">
          <div class="mv-head-left">
            <span class="sheet-badge">Model İnceleyici</span>
            <span class="mv-badge-count" id="mvCount">0</span>
          </div>
          <button class="sheet-close" id="mvCloseBtn" title="Kapat (Esc)">✕</button>
        </div>
        <div class="mv-toolbar">
          <select class="mv-select" id="mvDirSelect" title="Çıktı klasörü"></select>
          <button class="cmd-btn" id="mvRefreshBtn" title="Yenile">↻</button>
          <button class="cmd-btn" id="mvRevealBtn" title="Finder'da Göster">Finder</button>
          <button class="cmd-btn run" id="mvReviseBtn" title="Bu parça için revize yaz">Revize</button>
        </div>
        <div class="mv-stage" id="mvStage">
          <canvas class="mv-canvas" id="mvCanvas"></canvas>
          <div class="mv-image-wrap" id="mvImageWrap"><img id="mvImage" alt="Önizleme" /></div>
          <div class="mv-empty show" id="mvEmpty">
            <b>Model bekleniyor</b>
            <span>Modelleme tamamlandığında çıktı klasörü otomatik burada açılır.<br/>Destek: .glb, .stl, .obj + .png/.svg önizleme</span>
          </div>
          <div class="mv-hud-top">
            <div class="mv-chip" id="mvInfoName">—</div>
            <div class="mv-chip" id="mvInfoStats">—</div>
          </div>
          <div class="mv-cam-pip" id="mvCamPip">
            <video id="mvCamVideo" autoplay playsinline muted></video>
            <canvas class="mv-cam-skel" id="mvCamSkel" width="176" height="132"></canvas>
            <div class="mv-cam-edge left" id="mvCamEdgeL">‹</div>
            <div class="mv-cam-edge right" id="mvCamEdgeR">›</div>
            <div class="mv-cam-zone" id="mvCamZone">SW<div class="mv-cam-fill" id="mvCamFill"></div></div>
            <div class="mv-cam-dot" id="mvCamDot"></div>
            <div class="mv-cam-badge" id="mvCamBadge">El: Beklemede</div>
          </div>
          <button class="mv-nav-btn prev" id="mvPrevBtn" title="Önceki parça (←)">‹</button>
          <button class="mv-nav-btn next" id="mvNextBtn" title="Sonraki parça (→)">›</button>
          <div class="mv-hud-bottom">
            <div class="mv-view-pills">
              <button class="mv-pill" data-cam="front" title="Ön (1)">Ön</button>
              <button class="mv-pill" data-cam="side" title="Yan (2)">Yan</button>
              <button class="mv-pill" data-cam="top" title="Üst (3)">Üst</button>
              <button class="mv-pill active" data-cam="iso" title="İzometrik (4)">İzo</button>
            </div>
            <div class="mv-view-pills">
              <button class="mv-pill" id="mvGestureBtn" title="El hareketi kontrolü (G) · SW köşesinde beklet = ON/OFF (H)">El</button>
              <button class="mv-pill" id="mvWireBtn" title="Tel kafes (W)">Wire</button>
              <button class="mv-pill active" id="mvSpinBtn" title="Oto-dönüş (Space)">Spin</button>
              <button class="mv-pill" id="mvResetBtn" title="Sıfırla (R)">↺</button>
            </div>
          </div>
        </div>
        <div class="mv-strip" id="mvStrip"></div>
        <div class="mv-footer-hint">
          <span>Sürükle: Döndür · Tekerlek: Zoom · G: El (Açık avuç = ON, Yumruk = OFF)</span>
          <span>Küçük hareket: Döndür + Momentum · ← / →: Parça · R: Sıfırla</span>
        </div>
      `;

      this.elCount = this.panel.querySelector("#mvCount");
      this.elDirSelect = this.panel.querySelector("#mvDirSelect");
      this.elStage = this.panel.querySelector("#mvStage");
      this.elCanvas = this.panel.querySelector("#mvCanvas");
      this.elImgWrap = this.panel.querySelector("#mvImageWrap");
      this.elImg = this.panel.querySelector("#mvImage");
      this.elEmpty = this.panel.querySelector("#mvEmpty");
      this.elInfoName = this.panel.querySelector("#mvInfoName");
      this.elInfoStats = this.panel.querySelector("#mvInfoStats");
      this.elPrev = this.panel.querySelector("#mvPrevBtn");
      this.elNext = this.panel.querySelector("#mvNextBtn");
      this.elWire = this.panel.querySelector("#mvWireBtn");
      this.elSpin = this.panel.querySelector("#mvSpinBtn");
      this.elGesture = this.panel.querySelector("#mvGestureBtn");
      this.elCamPip = this.panel.querySelector("#mvCamPip");
      this.elCamVideo = this.panel.querySelector("#mvCamVideo");
      this.elCamSkel = this.panel.querySelector("#mvCamSkel");
      this.skelCtx = this.elCamSkel ? this.elCamSkel.getContext("2d") : null;
      this.elCamDot = this.panel.querySelector("#mvCamDot");
      this.elCamBadge = this.panel.querySelector("#mvCamBadge");
      this.elCamFill = this.panel.querySelector("#mvCamFill");
      this.elCamEdgeL = this.panel.querySelector("#mvCamEdgeL");
      this.elCamEdgeR = this.panel.querySelector("#mvCamEdgeR");
      this.elStrip = this.panel.querySelector("#mvStrip");
      this.hasNativeHand = Boolean(window.webkit?.messageHandlers?.handControl);
      this.nativePoseHold = { pose: "", since: 0 };
      this.nativeAnchor = null;
      window.__korteksHandUpdate = (payload) => this._handleNativeHandFrame(payload);
      window.__korteksHandStatus = (st) => this._handleNativeHandStatus(st);
    }

    _initGL() {
      const gl = this.elCanvas.getContext("webgl", { antialias: true, alpha: true });
      if (!gl) {
        this.elEmpty.innerHTML = "<b>WebGL kullanılamıyor</b><span>2D önizleme görselleri yine açılabilir.</span>";
        return;
      }
      this.gl = gl;

      const meshVS = `
        attribute vec3 aPos;
        attribute vec3 aNrm;
        uniform mat4 uMVP;
        varying vec3 vNrm;
        varying vec3 vPos;
        void main() {
          vNrm = aNrm;
          vPos = aPos;
          gl_Position = uMVP * vec4(aPos, 1.0);
        }
      `;
      const meshFS = `
        precision mediump float;
        varying vec3 vNrm;
        varying vec3 vPos;
        uniform vec3 uBaseColor;
        uniform vec3 uEye;
        uniform float uWire;
        void main() {
          if (uWire > 0.5) {
            gl_FragColor = vec4(uBaseColor * 1.15, 0.92);
            return;
          }
          vec3 N = normalize(vNrm);
          if (!gl_FrontFacing) N = -N;
          vec3 V = normalize(uEye - vPos);
          vec3 L1 = normalize(vec3(0.65, 0.85, 0.72));
          vec3 L2 = normalize(vec3(-0.75, 0.30, -0.45));
          vec3 L3 = normalize(vec3(0.15, -0.80, 0.50));
          float d1 = max(dot(N, L1), 0.0);
          float d2 = max(dot(N, L2), 0.0);
          float d3 = max(dot(N, L3), 0.0);
          vec3 H = normalize(L1 + V);
          float spec = pow(max(dot(N, H), 0.0), 34.0);
          float rim = pow(1.0 - max(dot(N, V), 0.0), 2.6);
          vec3 col = uBaseColor * (0.20 + d1 * 0.72 + d2 * 0.28 + d3 * 0.16);
          col += vec3(0.68, 0.95, 1.0) * (spec * 0.36 + rim * 0.22);
          col += vec3(1.0, 0.65, 0.28) * d2 * 0.10;
          gl_FragColor = vec4(col, 1.0);
        }
      `;
      const lineVS = `
        attribute vec3 aPos;
        uniform mat4 uMVP;
        void main() { gl_Position = uMVP * vec4(aPos, 1.0); }
      `;
      const lineFS = `
        precision mediump float;
        uniform vec4 uColor;
        void main() { gl_FragColor = uColor; }
      `;

      this.meshProg = createShaderProgram(gl, meshVS, meshFS);
      this.lineProg = createShaderProgram(gl, lineVS, lineFS);
      this.posBuf = gl.createBuffer();
      this.nrmBuf = gl.createBuffer();
      this.wireBuf = gl.createBuffer();
      this.gridBuf = gl.createBuffer();
      this._buildGrid(0);

      gl.enable(gl.DEPTH_TEST);
      gl.clearColor(0, 0, 0, 0);
    }

    _buildGrid(y) {
      if (!this.gl) return;
      const lines = [];
      const half = 2.4;
      const step = 0.4;
      for (let v = -half; v <= half + 0.001; v += step) {
        lines.push(v, y, -half, v, y, half);
        lines.push(-half, y, v, half, y, v);
      }
      this.gridCount = lines.length / 3;
      this.gl.bindBuffer(this.gl.ARRAY_BUFFER, this.gridBuf);
      this.gl.bufferData(this.gl.ARRAY_BUFFER, new Float32Array(lines), this.gl.STATIC_DRAW);
    }

    _resizeCanvas() {
      const rect = this.elStage.getBoundingClientRect();
      if (rect.width < 4 || rect.height < 4) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.floor(rect.width * dpr);
      const h = Math.floor(rect.height * dpr);
      if (this.elCanvas.width !== w || this.elCanvas.height !== h) {
        this.elCanvas.width = w;
        this.elCanvas.height = h;
      }
    }

    _bindEvents() {
      this.panel.querySelector("#mvCloseBtn").addEventListener("click", () => this.close());
      this.panel.querySelector("#mvRefreshBtn").addEventListener("click", () => this.loadList(this.activeDir));
      this.panel.querySelector("#mvRevealBtn").addEventListener("click", () => this.revealCurrent());
      this.panel.querySelector("#mvReviseBtn").addEventListener("click", () => {
        const cur = this.items[this.activeIndex];
        if (cur) this.onRevise(cur);
      });
      this.elDirSelect.addEventListener("change", () => this.loadList(this.elDirSelect.value));
      this.elPrev.addEventListener("click", () => this.step(-1));
      this.elNext.addEventListener("click", () => this.step(1));
      this.elWire.addEventListener("click", () => {
        this.wireframe = !this.wireframe;
        this.elWire.classList.toggle("active", this.wireframe);
      });
      this.elSpin.addEventListener("click", () => {
        this.autoSpin = !this.autoSpin;
        this.elSpin.classList.toggle("active", this.autoSpin);
      });
      this.elGesture.addEventListener("click", () => this.toggleGestureCamera());
      this.panel.querySelector("#mvResetBtn").addEventListener("click", () => this.setCameraPreset("iso"));
      this.panel.querySelectorAll("[data-cam]").forEach(btn => {
        btn.addEventListener("click", () => {
          this.setCameraPreset(btn.dataset.cam);
          this.panel.querySelectorAll("[data-cam]").forEach(b => b.classList.toggle("active", b === btn));
        });
      });

      // Orbit / Pan / Double-click reset gestures with momentum release
      let dragging = false;
      let panMode = false;
      let lx = 0, ly = 0;
      let lastMoveAt = 0;

      this.elStage.addEventListener("contextmenu", e => e.preventDefault());
      this.elStage.addEventListener("pointerdown", e => {
        if (e.target.closest("button")) return;
        dragging = true;
        panMode = e.button === 2 || e.shiftKey;
        lx = e.clientX;
        ly = e.clientY;
        lastMoveAt = performance.now();
        this.angVelYaw = 0;
        this.angVelPitch = 0;
        this.elStage.setPointerCapture?.(e.pointerId);
      });
      window.addEventListener("pointermove", e => {
        if (!dragging) return;
        const now = performance.now();
        const dt = Math.max(0.008, Math.min(0.08, (now - lastMoveAt) / 1000));
        lastMoveAt = now;
        const dx = e.clientX - lx;
        const dy = e.clientY - ly;
        lx = e.clientX;
        ly = e.clientY;
        if (this.isImageMode) {
          this.imgPanX += dx;
          this.imgPanY += dy;
          this._applyImageTransform();
          return;
        }
        if (panMode) {
          const factor = 0.0022 * this.targetDist;
          this.targetPanX -= dx * factor;
          this.targetPanY += dy * factor;
        } else {
          this.autoSpin = false;
          this.elSpin.classList.remove("active");
          const dYaw = -dx * 0.0085;
          const dPitch = dy * 0.0085;
          this.targetYaw += dYaw;
          this.targetPitch = Math.max(-1.42, Math.min(1.42, this.targetPitch + dPitch));
          this.angVelYaw = Math.max(-6.5, Math.min(6.5, this.angVelYaw * 0.5 + (dYaw / dt) * 0.5));
          this.angVelPitch = Math.max(-4.5, Math.min(4.5, this.angVelPitch * 0.5 + (dPitch / dt) * 0.5));
        }
      });
      window.addEventListener("pointerup", () => { dragging = false; });

      this.elStage.addEventListener("dblclick", e => {
        if (e.target.closest("button")) return;
        this.setCameraPreset("iso");
      });

      // Smooth zoom + trackpad two-finger horizontal swipe to switch parts
      let swipeAcc = 0;
      let swipeLock = 0;
      this.elStage.addEventListener("wheel", e => {
        if (!this.panel.classList.contains("open")) return;
        e.preventDefault();
        if (this.isImageMode && !e.ctrlKey && Math.abs(e.deltaX) > Math.abs(e.deltaY) * 1.6) {
          // Swipe horizontally in image preview to switch parts
        } else if (!e.ctrlKey && Math.abs(e.deltaX) > 28 && Math.abs(e.deltaX) > Math.abs(e.deltaY) * 2.2) {
          const now = performance.now();
          swipeAcc += e.deltaX;
          if (now > swipeLock && Math.abs(swipeAcc) > 65) {
            this.step(swipeAcc > 0 ? 1 : -1);
            swipeAcc = 0;
            swipeLock = now + 380;
          }
          return;
        }
        if (this.isImageMode) {
          const factor = e.deltaY < 0 ? 1.12 : 0.89;
          this.imgZoom = Math.max(0.4, Math.min(6, this.imgZoom * factor));
          this._applyImageTransform();
        } else {
          const zoomSpeed = e.ctrlKey ? 0.012 : 0.0028;
          this.targetDist = Math.max(1.0, Math.min(10.0, this.targetDist * Math.exp(e.deltaY * zoomSpeed)));
        }
      }, { passive: false });

      // Intuitive keyboard shortcuts when viewer is open & not typing in an input
      window.addEventListener("keydown", e => {
        if (!this.panel.classList.contains("open")) return;
        const tag = (document.activeElement?.tagName || "").toLowerCase();
        if (tag === "input" || tag === "textarea" || tag === "select") return;
        if (e.key === "Escape") { this.close(); return; }
        if (e.key === "ArrowRight" || e.key.toLowerCase() === "d") { e.preventDefault(); this.step(1); }
        else if (e.key === "ArrowLeft" || e.key.toLowerCase() === "a") { e.preventDefault(); this.step(-1); }
        else if (e.key.toLowerCase() === "r") { this.setCameraPreset("iso"); }
        else if (e.key.toLowerCase() === "w") { this.wireframe = !this.wireframe; this.elWire.classList.toggle("active", this.wireframe); }
        else if (e.key.toLowerCase() === "g") { this.toggleGestureCamera(); }
        else if (e.key.toLowerCase() === "h") { if (this.gestureEnabled) this.setGestureArmed(!this.gestureArmed); }
        else if (e.key === " ") { e.preventDefault(); this.autoSpin = !this.autoSpin; this.elSpin.classList.toggle("active", this.autoSpin); }
        else if (e.key === "1") { this.setCameraPreset("front"); }
        else if (e.key === "2") { this.setCameraPreset("side"); }
        else if (e.key === "3") { this.setCameraPreset("top"); }
        else if (e.key === "4") { this.setCameraPreset("iso"); }
      });

      window.addEventListener("resize", () => this._resizeCanvas());
    }

    _applyImageTransform() {
      this.elImg.style.transform = `translate3d(${this.imgPanX}px, ${this.imgPanY}px, 0) scale(${this.imgZoom})`;
    }

    setCameraPreset(name) {
      this.targetPanX = 0;
      this.targetPanY = 0;
      this.imgZoom = 1;
      this.imgPanX = 0;
      this.imgPanY = 0;
      this._applyImageTransform();
      if (name === "front") { this.targetYaw = 0; this.targetPitch = 0.06; this.targetDist = 3.8; this.autoSpin = false; }
      else if (name === "side") { this.targetYaw = Math.PI * 0.5; this.targetPitch = 0.06; this.targetDist = 3.8; this.autoSpin = false; }
      else if (name === "top") { this.targetYaw = 0; this.targetPitch = 1.38; this.targetDist = 4.0; this.autoSpin = false; }
      else { this.targetYaw = 0.65; this.targetPitch = 0.42; this.targetDist = 3.9; }
      this.elSpin.classList.toggle("active", this.autoSpin);
    }

    isOpen() {
      return this.panel.classList.contains("open");
    }

    open(targetDir = null, targetRel = null) {
      this.panel.classList.add("open");
      setTimeout(() => this._resizeCanvas(), 80);
      this.loadList(targetDir, targetRel);
    }

    close() {
      this.stopGestureCamera();
      if (!this.panel.classList.contains("open")) return;
      this.panel.classList.remove("open");
      this.onClose();
    }

    setGestureArmed(armed, announce = true) {
      this.gestureArmed = Boolean(armed);
      this.prevCentroid = null;
      this.filtX.reset();
      this.filtY.reset();
      this.angVelYaw = 0;
      this.angVelPitch = 0;
      this.lostFrames = 0;
      this.elCamPip.classList.toggle("armed", this.gestureArmed);
      this.elGesture.classList.toggle("gesture-armed", this.gestureEnabled && this.gestureArmed);
      this.elGesture.classList.toggle("gesture-standby", this.gestureEnabled && !this.gestureArmed);
      this.elCamBadge.textContent = this.gestureArmed ? "El: AKTİF" : "El: Beklemede (SW)";
      this.elGesture.textContent = this.gestureEnabled ? (this.gestureArmed ? "El: ON" : "El: OFF") : "El";
      if (announce) {
        if (this.gestureArmed) window.KorteksHUD?.sfx?.confirm?.();
        else window.KorteksHUD?.sfx?.panelClose?.();
        this.onToast(this.gestureArmed ? "El kontrolü AKTİF" : "El kontrolü beklemede (kilitli)");
      }
    }

    async toggleGestureCamera() {
      if (this.gestureEnabled) {
        this.stopGestureCamera();
        this.onToast("El kontrolü kapatıldı.");
        return;
      }
      if (this.hasNativeHand) {
        this.gestureEnabled = true;
        this.prevCentroid = null;
        this.nativeAnchor = null;
        this.nativePoseHold = { pose: "", since: 0 };
        this.filtX.reset();
        this.filtY.reset();
        this.elCamPip.classList.add("show", "native");
        this.setGestureArmed(false, false);
        this.elCamBadge.textContent = "Açık el = ON · Yumruk = OFF";
        window.webkit.messageHandlers.handControl.postMessage("start");
        this.onToast("Apple Vision El Takibi aktif — açık avuç: ON, yumruk: OFF.");
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        this.onToast("Bu ortamda kamera erişimi desteklenmiyor.");
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          video: { width: { ideal: 320 }, height: { ideal: 240 }, facingMode: "user" },
          audio: false,
        });
        this.camStream = stream;
        this.elCamVideo.srcObject = stream;
        this.gestureEnabled = true;
        this.prevFrame = null;
        this.prevCentroid = null;
        this.dwellStart = 0;
        this.elCamPip.classList.add("show");
        this.setGestureArmed(false, false);
        this.onToast("El kontrolü hazır — sağ üst SW halkasında 0.6 sn beklet (ON/OFF).");
        this.camTimer = window.setInterval(() => this._processCameraFrame(), 34);
      } catch {
        this.onToast("Kamera izni verilmedi (macOS Ayarlar → Gizlilik → Kamera).");
      }
    }

    stopGestureCamera() {
      if (this.hasNativeHand) {
        try { window.webkit.messageHandlers.handControl.postMessage("stop"); } catch {}
      }
      if (this.camTimer) {
        clearInterval(this.camTimer);
        this.camTimer = 0;
      }
      if (this.camStream) {
        this.camStream.getTracks().forEach(t => t.stop());
        this.camStream = null;
      }
      if (this.elCamVideo) this.elCamVideo.srcObject = null;
      this.gestureEnabled = false;
      this.gestureArmed = false;
      this.prevFrame = null;
      this.bgFrame = null;
      this.prevCentroid = null;
      this.nativeAnchor = null;
      this.nativePoseHold = { pose: "", since: 0 };
      this.filtX.reset();
      this.filtY.reset();
      this.angVelYaw = 0;
      this.angVelPitch = 0;
      this.dwellStart = 0;
      this.lastZoneHitAt = 0;
      this.lostFrames = 0;
      if (this.skelCtx && this.elCamSkel) {
        this.skelCtx.clearRect(0, 0, this.elCamSkel.width, this.elCamSkel.height);
      }
      this.elCamPip?.classList.remove("show", "armed", "native");
      this.elGesture?.classList.remove("gesture-armed", "gesture-standby");
      if (this.elGesture) this.elGesture.textContent = "El";
    }

    _handleNativeHandStatus(status) {
      if (status === "denied") {
        this.stopGestureCamera();
        this.onToast("Kamera izni verilmedi (macOS Ayarlar → Gizlilik → Kamera).");
      } else if (status === "no_camera" || status === "error") {
        this.stopGestureCamera();
        this.onToast("Kamera başlatılamadı.");
      }
    }

    _drawHandSkeleton(pts, armed, anchor) {
      const ctx = this.skelCtx;
      const cv = this.elCamSkel;
      if (!ctx || !cv) return;
      const w = cv.width, h = cv.height;
      ctx.clearRect(0, 0, w, h);

      // Subtle anchor cross shows your comfortable zero point (no need to raise your arm!)
      if (armed && anchor) {
        const ax = anchor.x * w, ay = anchor.y * h;
        ctx.strokeStyle = "rgba(56, 242, 255, 0.28)";
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.arc(ax, ay, 14, 0, Math.PI * 2);
        ctx.stroke();
        ctx.setLineDash([]);
      }

      if (!Array.isArray(pts) || pts.length < 21) return;
      const bones = [
        [0,1],[1,2],[2,3],[3,4],
        [0,5],[5,6],[6,7],[7,8],
        [0,9],[9,10],[10,11],[11,12],
        [0,13],[13,14],[14,15],[15,16],
        [0,17],[17,18],[18,19],[19,20],
        [5,9],[9,13],[13,17],
      ];
      const mainCol = armed ? "#38f2ff" : "#ff9f43";
      ctx.strokeStyle = armed ? "rgba(56, 242, 255, 0.78)" : "rgba(255, 159, 67, 0.72)";
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      for (const [a, b] of bones) {
        const pa = pts[a], pb = pts[b];
        if (!pa || !pb || pa[0] < 0 || pb[0] < 0) continue;
        ctx.moveTo(pa[0] * w, pa[1] * h);
        ctx.lineTo(pb[0] * w, pb[1] * h);
      }
      ctx.stroke();

      for (let i = 0; i < 21; i++) {
        const p = pts[i];
        if (!p || p[0] < 0) continue;
        ctx.fillStyle = (i === 4 || i === 8 || i === 12 || i === 16 || i === 20) ? "#ffffff" : mainCol;
        ctx.beginPath();
        ctx.arc(p[0] * w, p[1] * h, (i === 0 ? 3.2 : 2.1), 0, Math.PI * 2);
        ctx.fill();
      }
    }

    _handleNativeHandFrame(frame) {
      if (!this.gestureEnabled || !this.panel.classList.contains("open")) {
        this.stopGestureCamera();
        return;
      }
      if (!frame || !frame.detected) {
        this.elCamDot.style.opacity = "0";
        this._drawHandSkeleton(null, this.gestureArmed, this.nativeAnchor);
        this.prevCentroid = null;
        this.filtX.reset();
        this.filtY.reset();
        if (!this.gestureArmed) this.elCamBadge.textContent = "El göster (Açık=ON)";
        return;
      }

      const now = performance.now();
      const tSec = now * 0.001;
      const cx = this.filtX.filter(frame.cx, tSec);
      const cy = this.filtY.filter(frame.cy, tSec);
      const pose = frame.pose || "neutral";

      // Debounced pose clutch switch: Open Hand -> ON, Fist -> OFF (zero arm raising!)
      if (pose === "open" || pose === "fist") {
        if (this.nativePoseHold.pose !== pose) {
          this.nativePoseHold = { pose, since: now };
        } else if (now - this.nativePoseHold.since >= 220 && now > this.switchCooldownUntil) {
          if (pose === "open" && !this.gestureArmed) {
            this.switchCooldownUntil = now + 450;
            this.nativeAnchor = { x: cx, y: cy };
            this.setGestureArmed(true, true);
          } else if (pose === "fist" && this.gestureArmed) {
            this.switchCooldownUntil = now + 450;
            this.nativeAnchor = null;
            this.setGestureArmed(false, true);
          }
        }
      } else {
        this.nativePoseHold = { pose: "", since: 0 };
      }

      this._drawHandSkeleton(frame.pts, this.gestureArmed, this.nativeAnchor);
      this.elCamDot.style.left = `${(cx * 100).toFixed(1)}%`;
      this.elCamDot.style.top = `${(cy * 100).toFixed(1)}%`;
      this.elCamDot.style.opacity = "0.95";

      if (!this.gestureArmed) {
        this.elCamBadge.textContent = pose === "fist" ? "Yumruk: KİLİTLİ" : "Açık el = ON";
        this.prevCentroid = { x: cx, y: cy, t: now };
        return;
      }

      if (!this.nativeAnchor) this.nativeAnchor = { x: cx, y: cy };

      // 1) Relative-to-anchor continuous spin: shift hand slightly left/right from comfortable resting point
      const offX = cx - this.nativeAnchor.x;
      const offY = cy - this.nativeAnchor.y;
      if (Math.abs(offX) > 0.085) {
        this.autoSpin = false;
        this.elSpin.classList.remove("active");
        const dir = offX > 0 ? -1 : 1; // mirror-intuitive rotation direction
        const strength = Math.min(1.0, (Math.abs(offX) - 0.085) / 0.14);
        const targetVel = dir * (1.2 + strength * 2.4);
        this.angVelYaw = this.angVelYaw * 0.72 + targetVel * 0.28;
        this.elCamBadge.textContent = dir > 0 ? "El: Sürekli ←" : "El: Sürekli →";
      } else {
        this.elCamBadge.textContent = pose === "pinch" ? "El: Hassas (Pinch)" : "El: AKTİF";
      }

      // 2) Fast clean horizontal flick switches between parts in the folder; smaller motion drives silky momentum
      if (this.prevCentroid) {
        const dx = cx - this.prevCentroid.x;
        const dy = cy - this.prevCentroid.y;
        const dist = Math.hypot(dx, dy);
        const dt = Math.max(0.016, Math.min(0.12, (now - this.prevCentroid.t) / 1000));
        const vx = dx / dt;
        if (pose !== "pinch" && Math.abs(vx) > 2.25 && Math.abs(dy) < 0.085 && now > this.swipeCooldownUntil && this.items.length > 1) {
          this.swipeCooldownUntil = now + 820;
          this.angVelYaw = 0;
          this.angVelPitch = 0;
          this.step(vx > 0 ? 1 : -1);
          this.nativeAnchor = { x: cx, y: cy };
          this.prevCentroid = { x: cx, y: cy, t: now };
          return;
        }
        const deadzone = pose === "pinch" ? 0.0025 : 0.004;
        if (dist > deadzone && dist < 0.22) {
          this.autoSpin = false;
          this.elSpin.classList.remove("active");
          const gainY = pose === "pinch" ? 3.8 : 5.4;
          const gainP = pose === "pinch" ? 2.8 : 4.2;
          const pushYaw = -(dx / dt) * gainY;
          const pushPitch = (dy / dt) * gainP;
          this.angVelYaw = Math.max(-7.2, Math.min(7.2, this.angVelYaw * 0.40 + pushYaw * 0.60));
          this.angVelPitch = Math.max(-4.8, Math.min(4.8, this.angVelPitch * 0.45 + pushPitch * 0.55));
        }
      }
      // Gentle anchor drift when palm moves slowly vertically
      if (Math.abs(offY) > 0.14) {
        this.nativeAnchor.y += (cy - this.nativeAnchor.y) * 0.12;
      }
      this.prevCentroid = { x: cx, y: cy, t: now };
    }

    _processCameraFrame() {
      if (!this.gestureEnabled || !this.panel.classList.contains("open")) {
        this.stopGestureCamera();
        return;
      }
      const video = this.elCamVideo;
      if (!video || video.readyState < 2) return;

      const cw = this.camCanvas.width;
      const ch = this.camCanvas.height;
      this.camCtx.save();
      this.camCtx.scale(-1, 1);
      this.camCtx.drawImage(video, -cw, 0, cw, ch);
      this.camCtx.restore();

      const data = this.camCtx.getImageData(0, 0, cw, ch).data;
      const rawGray = new Float32Array(cw * ch);
      for (let i = 0, p = 0; i < rawGray.length; i++, p += 4) {
        rawGray[i] = (data[p] * 77 + data[p + 1] * 150 + data[p + 2] * 29) * 0.00390625;
      }

      // 3x3 box blur kills webcam sensor grain and micro flicker before frame diffing
      const gray = new Float32Array(cw * ch);
      for (let y = 1; y < ch - 1; y++) {
        const row = y * cw;
        for (let x = 1; x < cw - 1; x++) {
          const i = row + x;
          gray[i] = (
            rawGray[i - cw - 1] + rawGray[i - cw] + rawGray[i - cw + 1] +
            rawGray[i - 1] + rawGray[i] * 2 + rawGray[i + 1] +
            rawGray[i + cw - 1] + rawGray[i + cw] + rawGray[i + cw + 1]
          ) * 0.1;
        }
      }

      if (!this.prevFrame || !this.bgFrame) {
        this.prevFrame = new Float32Array(gray);
        this.bgFrame = new Float32Array(gray);
        return;
      }

      // Global ambient shift guard (auto-exposure flicker)
      let meanDiff = 0;
      let sampled = 0;
      for (let y = 2; y < ch - 2; y += 4) {
        for (let x = 2; x < cw - 2; x += 4) {
          meanDiff += Math.abs(gray[y * cw + x] - this.prevFrame[y * cw + x]);
          sampled++;
        }
      }
      meanDiff = sampled ? meanDiff / sampled : 0;
      const dynThresh = Math.max(15, Math.min(42, meanDiff * 2.1 + 11));
      const bgThresh = Math.max(20, Math.min(48, meanDiff * 2.2 + 16));

      // Combine slow background subtraction + skin-tone probability (rejects white ceiling lamps!)
      let sumWX = 0, sumWY = 0, sumW = 0, count = 0;
      let zoneHits = 0;
      let leftEdgeHits = 0;
      let rightEdgeHits = 0;
      let skinMaxCount = 0;
      for (let y = 2; y < ch - 2; y += 2) {
        const row = y * cw;
        for (let x = 2; x < cw - 2; x += 2) {
          const idx = row + x;
          const p = idx * 4;
          const r = data[p], g = data[p + 1], b = data[p + 2];
          const luma = gray[idx];

          // Reject blown-out lamps / specular glare
          const isGlare = luma > 232 && Math.abs(r - g) < 16 && Math.abs(g - b) < 16;
          if (isGlare) continue;

          // Classic YCbCr skin-tone detector (broad enough for warm/cool room lighting)
          const cb = 128 - 0.168736 * r - 0.331264 * g + 0.5 * b;
          const cr = 128 + 0.5 * r - 0.418688 * g - 0.081312 * b;
          const isSkin = (luma > 38 && luma < 228 && cb >= 74 && cb <= 132 && cr >= 128 && cr <= 178);

          const dynDiff = Math.abs(luma - this.prevFrame[idx]);
          const bgDiff = Math.abs(luma - this.bgFrame[idx]);
          const isFg = bgDiff > bgThresh || dynDiff > dynThresh;
          if (!isFg) {
            // Very slow background adaptation only on static pixels
            this.bgFrame[idx] = this.bgFrame[idx] * 0.985 + luma * 0.015;
            continue;
          }

          // Top-right SW circle matches CSS (right: 8px, top: 8px, 42px on 176x132 PiP)
          const inSwZone = x >= cw * 0.69 && x <= cw * 0.97 && y >= ch * 0.04 && y <= ch * 0.42;
          if (inSwZone && (isSkin || bgDiff > bgThresh * 1.1 || dynDiff > dynThresh)) {
            zoneHits++;
          }

          // Favor hand/skin pixels heavily so background shadows & head sway don't steal the dot
          const weightBase = Math.max(dynDiff, bgDiff * 0.75);
          const skinBoost = isSkin ? 3.2 : (dynDiff > dynThresh * 1.35 ? 0.55 : 0.0);
          if (skinBoost <= 0) continue;
          if (isSkin) skinMaxCount++;

          const w = weightBase * skinBoost;
          // Exclude static lower-center torso/head slightly unless strongly moving
          const centerStaticPenalty = (y > ch * 0.44 && x > cw * 0.32 && x < cw * 0.68 && dynDiff < dynThresh * 1.1) ? 0.25 : 1.0;
          const wf = w * centerStaticPenalty;
          sumWX += x * wf;
          sumWY += y * wf;
          sumW += wf;
          count++;
          if (x < cw * 0.28 && y >= ch * 0.16) leftEdgeHits++;
          if (x > cw * 0.72 && y >= ch * 0.42) rightEdgeHits++;
        }
      }

      // Update short-term frame reference cleanly
      for (let i = 0; i < gray.length; i++) {
        this.prevFrame[i] = this.prevFrame[i] * 0.52 + gray[i] * 0.48;
      }

      const now = performance.now();
      const tSec = now * 0.001;

      // Dwell inside top-right SW circle toggles ON <-> OFF (works even when hand is held STILL!)
      if (zoneHits >= 4 && now > this.switchCooldownUntil) {
        this.lastZoneHitAt = now;
        if (!this.dwellStart) this.dwellStart = now;
      }
      if (this.dwellStart && (now - this.lastZoneHitAt) <= 180 && now > this.switchCooldownUntil) {
        const progress = Math.min(1, (now - this.dwellStart) / 560);
        this.elCamFill.style.opacity = String(0.35 + progress * 0.65);
        this.elCamFill.style.transform = `rotate(${Math.round(progress * 360)}deg)`;
        if (progress >= 1) {
          this.dwellStart = 0;
          this.switchCooldownUntil = now + 1200;
          this.elCamFill.style.opacity = "0";
          this.setGestureArmed(!this.gestureArmed, true);
        }
        return;
      }
      this.dwellStart = 0;
      this.elCamFill.style.opacity = "0";

      // Ignore tiny/noisy bursts or full-frame lighting flashes (never kill coasting momentum!)
      if (count < 10 || (skinMaxCount < 6 && count < 28) || count > 640 || sumW <= 0) {
        this.lostFrames++;
        if (this.lostFrames > 4) {
          this.elCamDot.style.opacity = "0";
          this.elCamEdgeL?.classList.remove("active");
          this.elCamEdgeR?.classList.remove("active");
          this.prevCentroid = null;
          this.filtX.reset();
          this.filtY.reset();
        }
        return;
      }
      this.lostFrames = 0;

      const rawCx = (sumWX / sumW) / cw;
      const rawCy = (sumWY / sumW) / ch;
      const cx = this.filtX.filter(rawCx, tSec);
      const cy = this.filtY.filter(rawCy, tSec);

      this.elCamDot.style.left = `${(cx * 100).toFixed(1)}%`;
      this.elCamDot.style.top = `${(cy * 100).toFixed(1)}%`;
      this.elCamDot.style.opacity = "0.95";

      if (!this.gestureArmed) {
        this.elCamEdgeL?.classList.remove("active");
        this.elCamEdgeR?.classList.remove("active");
        this.prevCentroid = { x: cx, y: cy, t: now };
        return;
      }

      // Edge-hold continuous spin: holding hand on left/right side spins steadily in that direction
      const inLeftEdge = cx < 0.28 || leftEdgeHits >= 12;
      const inRightEdge = (cx > 0.72 && cy > 0.40) || rightEdgeHits >= 12;
      this.elCamEdgeL?.classList.toggle("active", inLeftEdge && !inRightEdge);
      this.elCamEdgeR?.classList.toggle("active", inRightEdge && !inLeftEdge);

      if (inLeftEdge && !inRightEdge) {
        this.autoSpin = false;
        this.elSpin.classList.remove("active");
        const strength = Math.max(0.45, Math.min(1.0, (0.34 - cx) / 0.28));
        const targetVel = 2.6 * strength;
        this.angVelYaw = this.angVelYaw * 0.76 + targetVel * 0.24;
        this.elCamBadge.textContent = "El: Sürekli ←";
        this.prevCentroid = { x: cx, y: cy, t: now };
        return;
      }
      if (inRightEdge && !inLeftEdge) {
        this.autoSpin = false;
        this.elSpin.classList.remove("active");
        const strength = Math.max(0.45, Math.min(1.0, (cx - 0.66) / 0.28));
        const targetVel = -2.6 * strength;
        this.angVelYaw = this.angVelYaw * 0.76 + targetVel * 0.24;
        this.elCamBadge.textContent = "El: Sürekli →";
        this.prevCentroid = { x: cx, y: cy, t: now };
        return;
      }
      this.elCamBadge.textContent = "El: AKTİF";

      if (this.prevCentroid) {
        const dx = cx - this.prevCentroid.x;
        const dy = cy - this.prevCentroid.y;
        const dist = Math.hypot(dx, dy);
        const dt = Math.max(0.016, Math.min(0.18, (now - this.prevCentroid.t) / 1000));

        // Reject sudden single-frame jumps (e.g. background shadow or glare)
        if (dist > 0.16) {
          this.prevCentroid = { x: cx, y: cy, t: now };
          return;
        }

        const vx = dx / dt;
        // Fast clean horizontal flick in the center switches between parts in the folder
        if (Math.abs(vx) > 2.85 && Math.abs(dy) < 0.065 && now > this.swipeCooldownUntil && this.items.length > 1) {
          this.swipeCooldownUntil = now + 780;
          this.step(vx > 0 ? 1 : -1);
          this.prevCentroid = { x: cx, y: cy, t: now };
          return;
        }

        // Momentum impulse: push harder -> glides longer smoothly after hand stops
        const deadzone = 0.0085;
        if (dist > deadzone) {
          this.autoSpin = false;
          this.elSpin.classList.remove("active");
          const scale = (dist - deadzone) / dist;
          const clampedDx = Math.max(-0.085, Math.min(0.085, dx * scale));
          const clampedDy = Math.max(-0.070, Math.min(0.070, dy * scale));
          const pushYaw = -(clampedDx / dt) * 2.85;
          const pushPitch = (clampedDy / dt) * 2.25;
          if (Math.abs(pushYaw) > Math.abs(this.angVelYaw) * 0.65) {
            this.angVelYaw = Math.max(-6.8, Math.min(6.8, this.angVelYaw * 0.42 + pushYaw * 0.58));
          } else {
            this.angVelYaw = Math.max(-6.8, Math.min(6.8, this.angVelYaw + pushYaw * 0.22));
          }
          this.angVelPitch = Math.max(-4.2, Math.min(4.2, this.angVelPitch * 0.50 + pushPitch * 0.50));
        }
      }
      this.prevCentroid = { x: cx, y: cy, t: now };
    }

    handleModelBatch(batch) {
      if (!batch || !batch.ts || batch.ts <= this.lastAutoBatchTs) return false;
      this.lastAutoBatchTs = batch.ts;
      this.open(batch.dir || "", batch.latestFile || null);
      this.onToast(`Model hazır: ${batch.folderName} (${batch.count} çıktı)`);
      window.KorteksHUD?.sfx?.confirm?.();
      return true;
    }

    async loadList(targetDir = null, selectRel = null) {
      try {
        const qDir = targetDir !== null && targetDir !== undefined ? `?dir=${encodeURIComponent(targetDir || "")}` : "";
        const res = await fetch(`/api/models3d${qDir}`);
        const data = await res.json();
        this.dirs = data.dirs || [];
        this.items = data.items || [];

        // If no explicit dir requested, auto-focus newest folder with models
        if (targetDir === null && this.dirs.length > 0 && this.items.length > 0) {
          const newestDir = this.dirs[0].dir;
          this.activeDir = newestDir;
          this.items = this.items.filter(it => it.dir === newestDir);
        } else {
          this.activeDir = targetDir || "";
        }

        this._renderDirSelect();
        this._renderStrip();
        this.elCount.textContent = String(this.items.length);

        if (!this.items.length) {
          this.activeIndex = -1;
          this.meshCount = 0;
          this.isImageMode = false;
          this.elImgWrap.classList.remove("show");
          this.elEmpty.classList.add("show");
          this.elEmpty.innerHTML = "<b>Bu klasörde 3D model yok</b><span>Modelleme tamamlandığında çıktılar burada görünür.</span>";
          this.elInfoName.textContent = "—";
          this.elInfoStats.textContent = "0 parça";
          this._updateNavButtons();
          return;
        }

        let idx = 0;
        if (selectRel) {
          const found = this.items.findIndex(it => it.rel === selectRel);
          if (found >= 0) idx = found;
        }
        await this.selectIndex(idx);
      } catch {
        this.elEmpty.classList.add("show");
        this.elEmpty.innerHTML = "<b>Liste alınamadı</b><span>Proje klasörünü kontrol edip yenileyebilirsin.</span>";
      }
    }

    _renderDirSelect() {
      this.elDirSelect.innerHTML = "";
      const allOpt = document.createElement("option");
      allOpt.value = "__all__";
      allOpt.textContent = "Tüm model klasörleri";
      this.elDirSelect.appendChild(allOpt);
      for (const d of this.dirs) {
        const opt = document.createElement("option");
        opt.value = d.dir;
        opt.textContent = `${d.label} (${d.meshCount} 3D${d.imageCount ? ` · ${d.imageCount} görsel` : ""})`;
        this.elDirSelect.appendChild(opt);
      }
      this.elDirSelect.value = this.activeDir;
    }

    _renderStrip() {
      this.elStrip.innerHTML = "";
      this.items.forEach((it, idx) => {
        const btn = document.createElement("button");
        btn.className = "mv-part" + (idx === this.activeIndex ? " active" : "");
        btn.title = it.rel;
        const kindLabel = it.kind === "mesh" ? it.ext.slice(1) : (it.kind === "image" ? "render" : it.ext.slice(1));
        btn.innerHTML = `<span class="mv-part-name">${it.name}</span><span class="mv-part-meta">${kindLabel} · ${formatBytes(it.size)}</span>`;
        btn.addEventListener("click", () => this.selectIndex(idx));
        this.elStrip.appendChild(btn);
      });
    }

    _updateNavButtons() {
      this.elPrev.disabled = this.items.length <= 1;
      this.elNext.disabled = this.items.length <= 1;
    }

    step(delta) {
      if (this.items.length <= 1) return;
      const next = (this.activeIndex + delta + this.items.length) % this.items.length;
      window.KorteksHUD?.sfx?.click?.();
      this.selectIndex(next);
    }

    async selectIndex(idx) {
      const it = this.items[idx];
      if (!it) return;
      this.activeIndex = idx;
      this._updateNavButtons();
      this.elStrip.querySelectorAll(".mv-part").forEach((el, i) => el.classList.toggle("active", i === idx));
      const activeEl = this.elStrip.querySelector(".mv-part.active");
      activeEl?.scrollIntoView({ behavior: "smooth", inline: "nearest", block: "nearest" });

      this.elInfoName.innerHTML = `<b>${idx + 1}/${this.items.length}</b> · ${it.name}`;
      this.elEmpty.classList.remove("show");

      const url = `/api/models3d/file?path=${encodeURIComponent(it.rel)}`;
      if (it.kind === "image") {
        this.isImageMode = true;
        this.meshCount = 0;
        this.imgZoom = 1;
        this.imgPanX = 0;
        this.imgPanY = 0;
        this._applyImageTransform();
        this.elImg.src = url;
        this.elImgWrap.classList.add("show");
        this.elInfoStats.textContent = `${it.ext.slice(1).toUpperCase()} · ${formatBytes(it.size)}`;
        return;
      }

      if (it.kind === "cad") {
        this.isImageMode = false;
        this.meshCount = 0;
        this.elImgWrap.classList.remove("show");
        this.elEmpty.classList.add("show");
        this.elEmpty.innerHTML = `<b>${it.name}</b><span>${it.ext.toUpperCase()} CAD dosyası (${formatBytes(it.size)}).<br/>İnteraktif önizleme için aynı klasördeki .glb/.stl/.obj parçasını seç veya Finder ile aç.</span>`;
        this.elInfoStats.textContent = `${it.ext.slice(1).toUpperCase()} · ${formatBytes(it.size)}`;
        return;
      }

      this.isImageMode = false;
      this.elImgWrap.classList.remove("show");
      this.elInfoStats.textContent = "Yükleniyor…";

      try {
        const res = await fetch(url);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const buf = await res.arrayBuffer();
        let parsed;
        if (it.ext === ".stl") parsed = parseSTL(buf);
        else if (it.ext === ".obj") parsed = parseOBJ(buf);
        else if (it.ext === ".glb") parsed = parseGLB(buf);
        else throw new Error("Desteklenmeyen format");

        const norm = normalizeGeometry(parsed, it.ext === ".stl");
        this._uploadGeometry(norm);
        const [w, h, d] = norm.sizeRaw;
        this.elInfoStats.innerHTML = `<b>${formatDim(w)}×${formatDim(d)}×${formatDim(h)}</b> · ${Math.round(norm.triCount).toLocaleString("tr-TR")} △`;
      } catch (err) {
        this.meshCount = 0;
        this.elEmpty.classList.add("show");
        this.elEmpty.innerHTML = `<b>Önizleme açılamadı</b><span>${err.message || "Dosya okunamadı."}</span>`;
        this.elInfoStats.textContent = "Hata";
      }
    }

    _uploadGeometry(geom) {
      if (!this.gl) return;
      const gl = this.gl;
      this.meshCount = geom.positions.length / 3;
      this.modelColor = geom.color || [0.36, 0.86, 0.96];
      this.floorY = geom.floorY;

      gl.bindBuffer(gl.ARRAY_BUFFER, this.posBuf);
      gl.bufferData(gl.ARRAY_BUFFER, geom.positions, gl.STATIC_DRAW);

      gl.bindBuffer(gl.ARRAY_BUFFER, this.nrmBuf);
      gl.bufferData(gl.ARRAY_BUFFER, geom.normals, gl.STATIC_DRAW);

      // Build lightweight wireframe edge buffer (cap at 30k triangles for smoothness)
      const triLimit = Math.min(geom.positions.length / 9, 30000);
      const wire = new Float32Array(triLimit * 18);
      for (let i = 0; i < triLimit; i++) {
        const s = i * 9;
        const d = i * 18;
        const ax = geom.positions[s], ay = geom.positions[s + 1], az = geom.positions[s + 2];
        const bx = geom.positions[s + 3], by = geom.positions[s + 4], bz = geom.positions[s + 5];
        const cx = geom.positions[s + 6], cy = geom.positions[s + 7], cz = geom.positions[s + 8];
        wire[d] = ax; wire[d + 1] = ay; wire[d + 2] = az; wire[d + 3] = bx; wire[d + 4] = by; wire[d + 5] = bz;
        wire[d + 6] = bx; wire[d + 7] = by; wire[d + 8] = bz; wire[d + 9] = cx; wire[d + 10] = cy; wire[d + 11] = cz;
        wire[d + 12] = cx; wire[d + 13] = cy; wire[d + 14] = cz; wire[d + 15] = ax; wire[d + 16] = ay; wire[d + 17] = az;
      }
      this.wireVerts = wire.length / 3;
      gl.bindBuffer(gl.ARRAY_BUFFER, this.wireBuf);
      gl.bufferData(gl.ARRAY_BUFFER, wire, gl.STATIC_DRAW);
      this._buildGrid(this.floorY - 0.01);
      this._resizeCanvas();
    }

    async revealCurrent() {
      const cur = this.items[this.activeIndex];
      const rel = cur ? cur.rel : (this.activeDir !== "__all__" ? this.activeDir : "");
      try {
        await fetch("/api/models3d/reveal", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: rel }),
        });
      } catch {
        this.onToast("Finder açılamadı.");
      }
    }

    _startLoop() {
      let last = performance.now();
      const render = (now) => {
        this.rafId = requestAnimationFrame(render);
        const dt = Math.min(0.05, (now - last) / 1000);
        last = now;
        if (!this.panel.classList.contains("open") || this.isImageMode || !this.gl) return;

        if (this.autoSpin) {
          this.targetYaw += dt * 0.42;
        } else if (Math.abs(this.angVelYaw) > 0.008 || Math.abs(this.angVelPitch) > 0.008) {
          // Low-friction inertial coasting so the model glides naturally after movement stops
          this.targetYaw += this.angVelYaw * dt;
          this.targetPitch = Math.max(-1.42, Math.min(1.42, this.targetPitch + this.angVelPitch * dt));
          this.angVelYaw *= Math.exp(-1.15 * dt);
          this.angVelPitch *= Math.exp(-2.10 * dt);
        } else {
          this.angVelYaw = 0;
          this.angVelPitch = 0;
        }
        const follow = 1.0 - Math.exp(-12.0 * dt);
        this.yaw += (this.targetYaw - this.yaw) * follow;
        this.pitch += (this.targetPitch - this.pitch) * follow;
        this.dist += (this.targetDist - this.dist) * follow;
        this.panX += (this.targetPanX - this.panX) * follow;
        this.panY += (this.targetPanY - this.panY) * follow;

        this._resizeCanvas();
        const gl = this.gl;
        const w = this.elCanvas.width;
        const h = this.elCanvas.height;
        if (w < 2 || h < 2) return;
        gl.viewport(0, 0, w, h);
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);

        const cp = Math.cos(this.pitch);
        const target = [this.panX, this.panY, 0];
        const eye = [
          target[0] + Math.sin(this.yaw) * cp * this.dist,
          target[1] + Math.sin(this.pitch) * this.dist,
          target[2] + Math.cos(this.yaw) * cp * this.dist,
        ];
        const proj = mat4.perspective(0.76, w / h, 0.05, 80);
        const view = mat4.lookAt(eye, target, [0, 1, 0]);
        const mvp = mat4.multiply(proj, view);

        // Draw subtle floor grid
        gl.useProgram(this.lineProg);
        const lPos = gl.getAttribLocation(this.lineProg, "aPos");
        gl.uniformMatrix4fv(gl.getUniformLocation(this.lineProg, "uMVP"), false, mvp);
        const isIron = document.body.classList.contains("iron-hud");
        gl.uniform4f(
          gl.getUniformLocation(this.lineProg, "uColor"),
          isIron ? 0.22 : 0.85,
          isIron ? 0.92 : 0.72,
          isIron ? 1.0 : 0.35,
          isIron ? 0.20 : 0.14
        );
        gl.bindBuffer(gl.ARRAY_BUFFER, this.gridBuf);
        gl.enableVertexAttribArray(lPos);
        gl.vertexAttribPointer(lPos, 3, gl.FLOAT, false, 0, 0);
        gl.drawArrays(gl.LINES, 0, this.gridCount);

        if (this.meshCount <= 0) return;

        // Solid or wireframe mesh
        gl.useProgram(this.meshProg);
        gl.uniformMatrix4fv(gl.getUniformLocation(this.meshProg, "uMVP"), false, mvp);
        gl.uniform3fv(gl.getUniformLocation(this.meshProg, "uBaseColor"), this.modelColor);
        gl.uniform3fv(gl.getUniformLocation(this.meshProg, "uEye"), eye);

        const aPos = gl.getAttribLocation(this.meshProg, "aPos");
        const aNrm = gl.getAttribLocation(this.meshProg, "aNrm");

        if (!this.wireframe) {
          gl.uniform1f(gl.getUniformLocation(this.meshProg, "uWire"), 0.0);
          gl.bindBuffer(gl.ARRAY_BUFFER, this.posBuf);
          gl.enableVertexAttribArray(aPos);
          gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, 0, 0);
          gl.bindBuffer(gl.ARRAY_BUFFER, this.nrmBuf);
          gl.enableVertexAttribArray(aNrm);
          gl.vertexAttribPointer(aNrm, 3, gl.FLOAT, false, 0, 0);
          gl.drawArrays(gl.TRIANGLES, 0, this.meshCount);
        } else {
          gl.uniform1f(gl.getUniformLocation(this.meshProg, "uWire"), 1.0);
          gl.bindBuffer(gl.ARRAY_BUFFER, this.wireBuf);
          gl.enableVertexAttribArray(aPos);
          gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, 0, 0);
          gl.disableVertexAttribArray(aNrm);
          gl.vertexAttrib3f(aNrm, 0, 1, 0);
          gl.drawArrays(gl.LINES, 0, this.wireVerts || 0);
        }
      };
      this.rafId = requestAnimationFrame(render);
    }
  }

  window.KorteksModelViewer = KorteksModelViewer;
})();
