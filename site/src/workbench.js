/* 2AM Logic / openkonnect — Interactive KiCad 10 MCP & Live IPC Workbench
 * Pure client-side ES6 controller consuming build-time introspected data from
 * scripts/build_site.py (#openkonnect-data). Zero external dependencies.
 */
(function () {
  "use strict";

  const dataEl = document.getElementById("openkonnect-data");
  if (!dataEl) {
    return;
  }
  const DATA = JSON.parse(dataEl.textContent);
  const BOARD = DATA.board;

  const state = {
    traceIdx: 0,
    stepIdx: 0,
    wireTab: "wire", // "wire" | "protocol" | "schema"
    frame: "board", // "board" | "file"
    layers: {
      "F.Cu": true,
      "In1.Cu": true,
      "In2.Cu": true,
      "B.Cu": true,
      zones: true,
      airwires: true,
    },
    inspected: null,
    userSelectedRefs: new Set(),
    userSelectedPads: new Set(),
    userSelectedCopper: new Set(),
    userSelectionActive: false,
    capSearch: "",
    capStatus: "all", // "all" | "live" | "specified"
    capDomain: "ALL", // "ALL" | "SES" | "SCH" | "LAY" | "PLC" | "RTE" | "REV" | "MFG"
    capBoundary: "all", // "all" | "ipc-live" | "file-level"
    expandedCapIds: new Set(["SES-06"]),
    configIdx: 0,
  };

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtCoord(xFile, yFile) {
    if (state.frame === "board") {
      const xb = (xFile - BOARD.frame_offset.x_mm).toFixed(2);
      const yb = (yFile - BOARD.frame_offset.y_mm).toFixed(2);
      return `(${xb}, ${yb}) mm [board]`;
    }
    return `(${xFile.toFixed(2)}, ${yFile.toFixed(2)}) mm [file]`;
  }

  function syntaxHighlightJson(obj) {
    const json = JSON.stringify(obj, null, 2);
    return esc(json).replace(
      /(&quot;(?:\\.|[^&])*?&quot;)(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g,
      function (match, strTok, colon, kw, num) {
        if (strTok) {
          if (colon) {
            return `<span class="tok-key">${strTok}</span>${colon}`;
          }
          if (
            strTok === "&quot;kicad_not_running&quot;" ||
            strTok === "&quot;ipc_disabled&quot;" ||
            strTok === "&quot;dirty_state_unknown&quot;" ||
            strTok === "&quot;document_dirty&quot;" ||
            strTok === "&quot;unsupported_on_this_kicad&quot;" ||
            strTok === "&quot;refused&quot;"
          ) {
            return `<span class="tok-err">${strTok}</span>`;
          }
          return `<span class="tok-str">${strTok}</span>`;
        }
        if (kw === "true" || kw === "false") {
          const cls = kw === "false" ? "tok-err" : "tok-bool";
          return `<span class="${cls}">${kw}</span>`;
        }
        if (kw === "null") {
          return `<span class="tok-null">${kw}</span>`;
        }
        if (num) {
          return `<span class="tok-num">${num}</span>`;
        }
        return match;
      }
    );
  }

  async function copyText(text, btn, defaultLabel) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      btn.textContent = "[COPIED]";
      setTimeout(function () {
        btn.textContent = defaultLabel;
      }, 1400);
    } catch (_err) {
      btn.textContent = "[COPY FAILED]";
      setTimeout(function () {
        btn.textContent = defaultLabel;
      }, 1400);
    }
  }

  function currentTrace() {
    return DATA.traces[state.traceIdx];
  }

  function currentStep() {
    return currentTrace().steps[state.stepIdx];
  }

  function getActiveSelection(step) {
    const cs = step.canvas_state;
    if (state.userSelectionActive) {
      return {
        refs: Array.from(state.userSelectedRefs).sort(),
        pads: Array.from(state.userSelectedPads).sort(),
        copper: Array.from(state.userSelectedCopper).sort(),
        source: "interactive_click",
      };
    }
    return {
      refs: cs.selected_refs || [],
      pads: cs.selected_pads || [],
      copper: cs.selected_copper || [],
      source: "trace_step",
    };
  }

  /* -- Simulator Chrome & Trace Controls ----------------------------------- */

  function renderTraceDeck() {
    const el = document.getElementById("trace-deck");
    el.innerHTML = DATA.traces
      .map(function (tr, idx) {
        const active = idx === state.traceIdx ? " active" : "";
        return (
          `<button type="button" class="trace-btn${active}" data-trace-idx="${idx}">` +
          `<span class="trace-index">${esc(tr.index_label)}</span>` +
          `<span class="trace-name">${esc(tr.name)}</span>` +
          `<span class="trace-desc">${esc(tr.short_desc)}</span>` +
          `</button>`
        );
      })
      .join("");

    el.querySelectorAll(".trace-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.traceIdx = Number(btn.getAttribute("data-trace-idx"));
        state.stepIdx = 0;
        state.userSelectionActive = false;
        state.userSelectedRefs.clear();
        state.userSelectedPads.clear();
        state.userSelectedCopper.clear();
        state.inspected = null;
        renderSimulator();
      });
    });
  }

  function renderStepBar() {
    const tr = currentTrace();
    const step = currentStep();
    const pillsEl = document.getElementById("step-pills");

    pillsEl.innerHTML = tr.steps
      .map(function (st, idx) {
        const active = idx === state.stepIdx ? " active" : "";
        const okAttr = st.response && st.response.ok === false ? "false" : "true";
        return (
          `<button type="button" class="step-pill${active}" data-ok="${okAttr}" data-step-idx="${idx}">` +
          `<span class="step-num">[${st.step_num}/${tr.steps.length}]</span>` +
          `<span>${esc(st.label)}</span>` +
          `</button>`
        );
      })
      .join("");

    pillsEl.querySelectorAll(".step-pill").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.stepIdx = Number(btn.getAttribute("data-step-idx"));
        state.userSelectionActive = false;
        state.inspected = null;
        renderSimulator();
      });
    });

    const prevBtn = document.getElementById("btn-step-prev");
    const nextBtn = document.getElementById("btn-step-next");
    prevBtn.disabled = state.stepIdx === 0;
    nextBtn.disabled = state.stepIdx >= tr.steps.length - 1;

    const narrEl = document.getElementById("step-narrative");
    narrEl.innerHTML =
      `<span class="tag-pill accent-orange">${esc(step.spec_id)}</span> ` +
      `<code>${esc(step.tool)}()</code> — ${esc(step.narrative)}`;

    const dirtyPill = document.getElementById("step-dirty-pill");
    const dirtyInfo = step.canvas_state.dirty_badge || {
      tone: "orange",
      label: 'dirty: "unknown" (KiCad 10)',
    };
    dirtyPill.className = `tag-pill accent-${dirtyInfo.tone}`;
    dirtyPill.textContent = dirtyInfo.label;

    const ipcBadge = document.getElementById("ipc-status-badge");
    const ipcText = document.getElementById("ipc-status-text");
    ipcBadge.setAttribute("data-state", step.ipc_badge.state);
    ipcText.textContent = step.ipc_badge.text;
  }

  /* -- Interactive 4-Layer SVG PCB Canvas ---------------------------------- */

  function renderLayerToolbar() {
    const container = document.getElementById("layer-toggles");
    const defs = [
      { key: "F.Cu", label: "F.Cu", color: "#ffa028" },
      { key: "In1.Cu", label: "In1.Cu (GND)", color: "#2aa8b0" },
      { key: "In2.Cu", label: "In2.Cu (3V3)", color: "#cc7d1a" },
      { key: "B.Cu", label: "B.Cu", color: "#3ee0e8" },
      { key: "zones", label: "Zones/Keepout", color: "#8d97a5" },
      { key: "airwires", label: "DRC Airwires", color: "#ff4d4d" },
    ];
    container.innerHTML = defs
      .map(function (d) {
        const on = state.layers[d.key] ? " on" : "";
        return (
          `<button type="button" class="layer-btn${on}" data-layer="${esc(d.key)}">` +
          `<span class="layer-swatch" style="background:${d.color}"></span>` +
          `<span>${esc(d.label)}</span>` +
          `</button>`
        );
      })
      .join("");

    container.querySelectorAll(".layer-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const key = btn.getAttribute("data-layer");
        state.layers[key] = !state.layers[key];
        renderLayerToolbar();
        renderPcbCanvas();
      });
    });

    const frameBtn = document.getElementById("btn-frame-toggle");
    frameBtn.textContent =
      state.frame === "board"
        ? "C-1 Frame: board (0, 0)"
        : `C-1 Frame: file (${BOARD.frame_offset.x_mm}, ${BOARD.frame_offset.y_mm})`;
  }

  function renderPcbCanvas() {
    const step = currentStep();
    const cs = step.canvas_state;
    const sel = getActiveSelection(step);
    const svg = document.getElementById("pcb-svg");

    const ox = BOARD.frame_offset.x_mm; // 100.0
    const oy = BOARD.frame_offset.y_mm; // 50.0
    const bw = BOARD.width_mm; // 52.0
    const bh = BOARD.height_mm; // 38.0

    // SVG viewBox in file-frame mm with ruler margin around [100..152, 50..88]
    const vx0 = ox - 5.5;
    const vy0 = oy - 5.0;
    const vw = bw + 9.0;
    const vh = bh + 9.2;
    svg.setAttribute("viewBox", `${vx0} ${vy0} ${vw} ${vh}`);

    const hlRefs = new Set([...(cs.highlight_refs || []), ...sel.refs]);
    const hlPads = new Set([...(cs.highlight_pads || []), ...sel.pads]);
    const hlNets = new Set(cs.highlight_nets || []);
    const selRefs = new Set(sel.refs);
    const selPads = new Set(sel.pads);
    const selCopper = new Set(sel.copper);

    const parts = [];

    // Defs for keepout hatching
    parts.push(
      `<defs>` +
        `<pattern id="keepout-hatch" width="1.4" height="1.4" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">` +
        `<line x1="0" y1="0" x2="0" y2="1.4" stroke="#ff4d4d" stroke-width="0.24" stroke-opacity="0.55" />` +
        `</pattern>` +
        `</defs>`
    );

    // Millimeter Rulers (top X and left Y, honoring C-1 frame toggle)
    parts.push(`<g class="svg-rulers" font-family="ui-monospace, Menlo, monospace" font-size="1.25" fill="#8d97a5">`);
    for (let dx = 0; dx <= bw; dx += 10) {
      const fx = ox + dx;
      const label = state.frame === "board" ? `${dx}` : `${fx}`;
      parts.push(
        `<line x1="${fx}" y1="${oy - 1.5}" x2="${fx}" y2="${oy - 0.5}" stroke="#8d97a5" stroke-width="0.18" />` +
          `<text x="${fx}" y="${oy - 2.1}" text-anchor="middle">${label}</text>`
      );
    }
    for (let dy = 0; dy <= bh; dy += 10) {
      const fy = oy + dy;
      const label = state.frame === "board" ? `${dy}` : `${fy}`;
      parts.push(
        `<line x1="${ox - 1.5}" y1="${fy}" x2="${ox - 0.5}" y2="${fy}" stroke="#8d97a5" stroke-width="0.18" />` +
          `<text x="${ox - 2.0}" y="${fy + 0.42}" text-anchor="end">${label}</text>`
      );
    }
    parts.push(
      `<text x="${ox + bw}" y="${oy + bh + 2.4}" text-anchor="end" fill="#3ee0e8" font-size="1.15">` +
        `stm32g4-motor-ctrl.kicad_pcb · 52×38 mm (${state.frame} frame)` +
        `</text>`
    );
    parts.push(`</g>`);

    // Board substrate & Edge.Cuts closed polygon loop
    const pts = BOARD.outline_points_file_mm
      .map(function (p) {
        return `${p.x_mm},${p.y_mm}`;
      })
      .join(" ");
    const outlineStroke = cs.highlight_outline ? "#ffa028" : "#3ee0e8";
    const outlineWidth = cs.highlight_outline ? "0.52" : "0.32";
    parts.push(
      `<polygon points="${pts}" fill="#10141b" stroke="${outlineStroke}" stroke-width="${outlineWidth}" />`
    );

    // Inner plane tint when In1.Cu / In2.Cu active
    if (state.layers["In1.Cu"] && state.layers.zones) {
      parts.push(
        `<rect x="${ox + 1.4}" y="${oy + 1.4}" width="${bw - 2.8}" height="${bh - 2.8}" ` +
          `fill="rgba(42, 168, 176, 0.05)" stroke="#2aa8b0" stroke-width="0.16" stroke-dasharray="1.0,0.8" />`
      );
    }
    if (state.layers["In2.Cu"] && state.layers.zones) {
      parts.push(
        `<rect x="${ox + 2.2}" y="${oy + 2.2}" width="${bw - 4.4}" height="${bh - 4.4}" ` +
          `fill="none" stroke="#cc7d1a" stroke-width="0.14" stroke-dasharray="0.6,1.1" opacity="0.65" />`
      );
    }

    // Mounting hole loops (role: "hole" in LAY-08)
    BOARD.mounting_holes_file_mm.forEach(function (mh) {
      parts.push(
        `<g>` +
          `<circle cx="${mh.x_mm}" cy="${mh.y_mm}" r="${mh.courtyard_r_mm}" fill="none" stroke="#232a36" stroke-width="0.18" />` +
          `<circle cx="${mh.x_mm}" cy="${mh.y_mm}" r="${mh.radius_mm}" fill="#0b0e13" stroke="${outlineStroke}" stroke-width="0.26" />` +
          `</g>`
      );
    });

    // Zones & Rule-Area Keepouts (LAY-06)
    if (state.layers.zones) {
      BOARD.zones.forEach(function (z) {
        if (z.kind === "rule_area") {
          const b = z.box_file_mm;
          parts.push(
            `<g class="pcb-hit" data-hit-kind="zone" data-hit-id="${esc(z.id)}">` +
              `<rect x="${b.x0}" y="${b.y0}" width="${b.x1 - b.x0}" height="${b.y1 - b.y0}" ` +
              `fill="url(#keepout-hatch)" stroke="#ff4d4d" stroke-width="0.24" stroke-dasharray="0.7,0.5" />` +
              `<text x="${b.x0 + 0.4}" y="${b.y1 - 0.45}" font-family="ui-monospace, monospace" font-size="1.0" fill="#ff4d4d">KEEPOUT</text>` +
              `</g>`
          );
        }
      });
    }

    // Copper tracks, arcs & vias (LAY-05)
    const copperItems = cs.routed_can
      ? BOARD.copper_initial.concat(BOARD.copper_routed_delta)
      : BOARD.copper_initial;

    copperItems.forEach(function (c) {
      if (c.kind === "via") {
        const vis = c.layers.some(function (ly) {
          return state.layers[ly];
        });
        if (!vis) {
          return;
        }
        const isHl = hlNets.has(c.net) || selCopper.has(c.id) || (c.is_new_route && cs.routed_can);
        const ringColor = isHl ? "#3ee0e8" : "#c6cdd6";
        parts.push(
          `<g class="pcb-hit" data-hit-kind="via" data-hit-id="${esc(c.id)}">` +
            `<circle cx="${c.x_file_mm}" cy="${c.y_file_mm}" r="${c.diameter_mm / 2}" fill="${ringColor}" stroke="#0b0e13" stroke-width="0.1" />` +
            `<circle cx="${c.x_file_mm}" cy="${c.y_file_mm}" r="${c.drill_mm / 2}" fill="#0b0e13" />` +
            `</g>`
        );
        return;
      }

      if (!state.layers[c.layer]) {
        return;
      }
      const isNetHl = hlNets.has(c.net) || selCopper.has(c.id) || (c.is_new_route && cs.routed_can);
      let stroke = c.layer === "B.Cu" ? "#2aa8b0" : "#cc7d1a";
      if (isNetHl) {
        stroke = c.layer === "B.Cu" ? "#3ee0e8" : "#ffa028";
      }
      const width = isNetHl ? Math.max(c.width_mm * 1.45, 0.36) : Math.max(c.width_mm, 0.24);

      if (c.kind === "arc") {
        parts.push(
          `<path class="pcb-hit" data-hit-kind="arc" data-hit-id="${esc(c.id)}" ` +
            `d="${esc(c.svg_path)}" fill="none" stroke="${stroke}" stroke-width="${width}" stroke-linecap="round" />`
        );
      } else {
        parts.push(
          `<line class="pcb-hit" data-hit-kind="track" data-hit-id="${esc(c.id)}" ` +
            `x1="${c.x1_file_mm}" y1="${c.y1_file_mm}" x2="${c.x2_file_mm}" y2="${c.y2_file_mm}" ` +
            `stroke="${stroke}" stroke-width="${width}" stroke-linecap="round" />`
        );
      }
    });

    // Footprints & Pads (LAY-02, LAY-03)
    // Draw B.Cu footprints first so F.Cu components sit cleanly on top
    const orderedFps = BOARD.footprints.slice().sort(function (a, b) {
      return a.layer === "B.Cu" && b.layer !== "B.Cu" ? -1 : 1;
    });

    orderedFps.forEach(function (fp) {
      if (!state.layers[fp.layer]) {
        return;
      }
      const isBack = fp.layer === "B.Cu";
      const isRefHl = hlRefs.has(fp.ref);
      const isRefSel = selRefs.has(fp.ref);
      const x0 = fp.x_file_mm - fp.w_mm / 2;
      const y0 = fp.y_file_mm - fp.h_mm / 2;

      let bodyStroke = isBack ? "#2aa8b0" : "#556173";
      let bodyFill = isBack ? "rgba(42, 168, 176, 0.08)" : "rgba(22, 27, 36, 0.88)";
      let strokeW = "0.22";
      if (isRefSel) {
        bodyStroke = "#3ee0e8";
        bodyFill = "rgba(62, 224, 232, 0.14)";
        strokeW = "0.42";
      } else if (isRefHl) {
        bodyStroke = "#ffa028";
        bodyFill = "rgba(255, 160, 40, 0.12)";
        strokeW = "0.38";
      }

      parts.push(`<g class="pcb-hit" data-hit-kind="footprint" data-hit-ref="${esc(fp.ref)}">`);
      parts.push(
        `<rect class="fp-body" x="${x0}" y="${y0}" width="${fp.w_mm}" height="${fp.h_mm}" ` +
          `fill="${bodyFill}" stroke="${bodyStroke}" stroke-width="${strokeW}" ` +
          `${isBack ? 'stroke-dasharray="0.6,0.4"' : ""} />`
      );
      // Pin-1 orientation dot
      parts.push(
        `<circle cx="${x0 + 0.65}" cy="${y0 + 0.65}" r="0.24" fill="${isBack ? "#3ee0e8" : "#ffa028"}" />`
      );

      // Pads
      fp.pads.forEach(function (p) {
        const padSel = selPads.has(p.name);
        const padHl = hlPads.has(p.name) || (p.net && hlNets.has(p.net));
        let padFill = isBack ? "#2aa8b0" : "#d08728";
        let padStroke = "#0b0e13";
        if (padSel) {
          padFill = "#3ee0e8";
          padStroke = "#ffffff";
        } else if (padHl) {
          padFill = "#ffa028";
          padStroke = "#3ee0e8";
        }
        parts.push(
          `<rect class="pcb-hit" data-hit-kind="pad" data-hit-pad="${esc(p.name)}" ` +
            `x="${p.x_file_mm - p.w_mm / 2}" y="${p.y_file_mm - p.h_mm / 2}" ` +
            `width="${p.w_mm}" height="${p.h_mm}" fill="${padFill}" stroke="${padStroke}" stroke-width="0.1" />`
        );
      });

      // Refdes & compact value label
      const labelColor = isRefSel ? "#3ee0e8" : isRefHl ? "#ffa028" : "#c6cdd6";
      parts.push(
        `<text x="${fp.x_file_mm}" y="${fp.y_file_mm + 0.35}" text-anchor="middle" ` +
          `font-family="ui-monospace, Menlo, monospace" font-size="1.35" font-weight="700" fill="${labelColor}">` +
          `${esc(fp.ref)}` +
          `</text>`
      );
      if (fp.w_mm >= 4.5 && fp.h_mm >= 3.6) {
        parts.push(
          `<text x="${fp.x_file_mm}" y="${fp.y_file_mm + 1.75}" text-anchor="middle" ` +
            `font-family="ui-monospace, Menlo, monospace" font-size="0.92" fill="#8d97a5">` +
            `${esc(fp.short_label || fp.value)}` +
            `</text>`
        );
      }
      parts.push(`</g>`);
    });

    // Unrouted DRC airwires & finding markers (Trace 3 / pre-handoff)
    if (state.layers.airwires && !cs.routed_can) {
      BOARD.airwires_unrouted.forEach(function (aw) {
        const emph = cs.show_airwires;
        parts.push(
          `<g>` +
            `<line x1="${aw.x1_file_mm}" y1="${aw.y1_file_mm}" x2="${aw.x2_file_mm}" y2="${aw.y2_file_mm}" ` +
            `stroke="#ff4d4d" stroke-width="${emph ? "0.34" : "0.2"}" stroke-dasharray="0.8,0.55" opacity="${emph ? "0.95" : "0.55"}" />` +
            `</g>`
        );
      });
    }

    if (cs.finding_markers && cs.finding_markers.length > 0) {
      cs.finding_markers.forEach(function (m) {
        const color = m.severity === "error" ? "#ff4d4d" : "#ffa028";
        parts.push(
          `<g>` +
            `<circle cx="${m.x_file_mm}" cy="${m.y_file_mm}" r="1.45" fill="none" stroke="${color}" stroke-width="0.28" />` +
            `<line x1="${m.x_file_mm - 1.9}" y1="${m.y_file_mm}" x2="${m.x_file_mm + 1.9}" y2="${m.y_file_mm}" stroke="${color}" stroke-width="0.2" />` +
            `<line x1="${m.x_file_mm}" y1="${m.y_file_mm - 1.9}" x2="${m.x_file_mm}" y2="${m.y_file_mm + 1.9}" stroke="${color}" stroke-width="0.2" />` +
            `</g>`
        );
      });
    }

    // Marquee selection box (SES-08 get_selection / LAY-02 box query)
    if (cs.marquee_file_mm && !state.userSelectionActive) {
      const mq = cs.marquee_file_mm;
      const mqColor = cs.marquee_kind === "query" ? "#ffa028" : "#3ee0e8";
      parts.push(
        `<rect x="${mq.x0}" y="${mq.y0}" width="${mq.x1 - mq.x0}" height="${mq.y1 - mq.y0}" ` +
          `fill="rgba(62, 224, 232, 0.05)" stroke="${mqColor}" stroke-width="0.28" stroke-dasharray="1.1,0.7" />`
      );
    }

    // C-1 Frame Offset origin crosshair at (100, 50)
    parts.push(
      `<g>` +
        `<circle cx="${ox}" cy="${oy}" r="0.7" fill="none" stroke="#ffa028" stroke-width="0.2" />` +
        `<line x1="${ox - 1.1}" y1="${oy}" x2="${ox + 1.1}" y2="${oy}" stroke="#ffa028" stroke-width="0.2" />` +
        `<line x1="${ox}" y1="${oy - 1.1}" x2="${ox}" y2="${oy + 1.1}" stroke="#ffa028" stroke-width="0.2" />` +
        `</g>`
    );

    svg.innerHTML = parts.join("");

    // Diagnostic overlay for kicad_not_running / ipc_disabled (Trace 5)
    const overlay = document.getElementById("pcb-diag-overlay");
    if (cs.ipc_mode === "kicad_not_running") {
      overlay.hidden = false;
      overlay.setAttribute("data-kind", "kicad_not_running");
      document.getElementById("pcb-diag-code").textContent =
        "SES-07 FAIL-FAST · error.code = kicad_not_running (retryable: false)";
      document.getElementById("pcb-diag-title").textContent =
        "No KiCad 10 process or UNIX IPC socket detected.";
      document.getElementById("pcb-diag-steps").innerHTML =
        `<li>Probed <code>/tmp/kicad/api.sock</code>: <code>process_found: false</code>, <code>socket_found: false</code>.</li>` +
        `<li>Contract C-7 enforced: <code>openkonnect</code> never silently falls back to reading stale disk files when live IPC is requested.</li>` +
        `<li>Remediation: Launch <strong>KiCad 10</strong> and open <code>stm32g4-motor-ctrl.kicad_pcb</code> (advance to Step 2).</li>`;
    } else if (cs.ipc_mode === "ipc_disabled") {
      overlay.hidden = false;
      overlay.setAttribute("data-kind", "ipc_disabled");
      document.getElementById("pcb-diag-code").textContent =
        "SES-01 PROBE DATA · state = ipc_disabled (api_enabled_in_config: false)";
      document.getElementById("pcb-diag-title").textContent =
        "KiCad 10 is running, but its IPC API server is off (default on fresh installs).";
      document.getElementById("pcb-diag-steps").innerHTML =
        `<li><code>session_status</code> returns this state as structured data (<code>ok: true</code>) rather than crashing.</li>` +
        `<li>In KiCad 10, open <code>${esc(DATA.session_defaults.ipc_preference)}</code> and check the box (sets <code>api.enable_server: true</code> in <code>kicad_common.json</code>).</li>` +
        `<li>Restart KiCad 10 and verify with <code>uv run openkonnect status</code> (advance to Step 3).</li>`;
    } else {
      overlay.hidden = true;
    }

    bindPcbHits();
    renderInspectorStrip();
  }

  function bindPcbHits() {
    const svg = document.getElementById("pcb-svg");
    svg.querySelectorAll(".pcb-hit").forEach(function (node) {
      node.addEventListener("click", function (ev) {
        ev.stopPropagation();
        const kind = node.getAttribute("data-hit-kind");
        state.userSelectionActive = true;

        if (kind === "pad") {
          const padName = node.getAttribute("data-hit-pad");
          if (state.userSelectedPads.has(padName)) {
            state.userSelectedPads.delete(padName);
          } else {
            state.userSelectedPads.add(padName);
          }
          state.inspected = { kind: "pad", key: padName };
        } else if (kind === "footprint") {
          const ref = node.getAttribute("data-hit-ref");
          if (state.userSelectedRefs.has(ref)) {
            state.userSelectedRefs.delete(ref);
          } else {
            state.userSelectedRefs.add(ref);
          }
          state.inspected = { kind: "footprint", key: ref };
        } else {
          const id = node.getAttribute("data-hit-id");
          if (state.userSelectedCopper.has(id)) {
            state.userSelectedCopper.delete(id);
          } else {
            state.userSelectedCopper.add(id);
          }
          state.inspected = { kind: kind, key: id };
        }
        renderPcbCanvas();
      });
    });
  }

  function renderInspectorStrip() {
    const step = currentStep();
    const sel = getActiveSelection(step);
    const objEl = document.getElementById("pcb-object-inspector");
    const selEl = document.getElementById("pcb-selection-readout");

    if (!state.inspected) {
      const defRef = (sel.refs && sel.refs[0]) || "U1";
      const fp = BOARD.footprints.find(function (f) {
        return f.ref === defRef;
      }) || BOARD.footprints[0];
      objEl.innerHTML =
        `<div><strong class="val-orange">${esc(fp.ref)}</strong> · <code>${esc(fp.value)}</code> (${esc(fp.layer)}, ${fp.pads.length} pads, locked: ${fp.locked})</div>` +
        `<div>lib: <code>${esc(fp.library_id)}</code></div>` +
        `<div>pos: <code>${esc(fmtCoord(fp.x_file_mm, fp.y_file_mm))}</code> · click any pad/footprint/track to inspect</div>`;
    } else if (state.inspected.kind === "footprint") {
      const fp = BOARD.footprints.find(function (f) {
        return f.ref === state.inspected.key;
      });
      if (fp) {
        const nets = Array.from(
          new Set(
            fp.pads
              .map(function (p) {
                return p.net;
              })
              .filter(Boolean)
          )
        );
        objEl.innerHTML =
          `<div><strong class="val-orange">${esc(fp.ref)}</strong> · <code>${esc(fp.value)}</code> (${esc(fp.layer)}, side: ${esc(fp.side)}, locked: ${fp.locked})</div>` +
          `<div>pos: <code>${esc(fmtCoord(fp.x_file_mm, fp.y_file_mm))}</code> · lib: <code>${esc(fp.library_id)}</code></div>` +
          `<div>nets (${nets.length}): <code>${esc(nets.join(", "))}</code></div>`;
      }
    } else if (state.inspected.kind === "pad") {
      let foundPad = null;
      BOARD.footprints.forEach(function (fp) {
        fp.pads.forEach(function (p) {
          if (p.name === state.inspected.key) {
            foundPad = p;
          }
        });
      });
      if (foundPad) {
        objEl.innerHTML =
          `<div><strong class="val-cyan">${esc(foundPad.name)}</strong> · shape: <code>${esc(foundPad.shape)}</code> (${foundPad.w_mm}×${foundPad.h_mm} mm)</div>` +
          `<div>net: <code>${esc(foundPad.net || "null (unconnected)")}</code> · layers: <code>${esc(foundPad.layers.join(", "))}</code></div>` +
          `<div>pos: <code>${esc(fmtCoord(foundPad.x_file_mm, foundPad.y_file_mm))}</code></div>`;
      }
    } else if (state.inspected.kind === "zone") {
      const z = BOARD.zones.find(function (item) {
        return item.id === state.inspected.key;
      });
      if (z) {
        objEl.innerHTML =
          `<div><strong class="val-red">${esc(z.id)}</strong> (session-scoped · <code>no_file_reference: true</code>)</div>` +
          `<div>kind: <code>${esc(z.kind)}</code> · layers: <code>${esc(z.layers.join(", "))}</code></div>` +
          `<div>keepouts: <code>copper: true, vias: true</code> (under L1 switching node)</div>`;
      }
    } else {
      const allCopper = BOARD.copper_initial.concat(BOARD.copper_routed_delta);
      const c = allCopper.find(function (item) {
        return item.id === state.inspected.key;
      });
      if (c) {
        const ptX = c.kind === "via" ? c.x_file_mm : c.x1_file_mm;
        const ptY = c.kind === "via" ? c.y_file_mm : c.y1_file_mm;
        const detail =
          c.kind === "via"
            ? `span: ${c.layers.join("→")} · Ø${c.diameter_mm}/${c.drill_mm}mm (${c.via_type})`
            : `layer: ${c.layer} · width: ${c.width_mm}mm · len: ${c.length_mm}mm`;
        objEl.innerHTML =
          `<div><strong class="val-cyan">${esc(c.id)}</strong> (${esc(c.kind)} · <code>no_file_reference: true</code>)</div>` +
          `<div>net: <code>${esc(c.net || "null")}</code> · ${esc(detail)}</div>` +
          `<div>anchor: <code>${esc(fmtCoord(ptX, ptY))}</code></div>`;
      }
    }

    // Selection summary (SES-08 get_selection shape)
    const netsSet = new Set();
    BOARD.footprints.forEach(function (fp) {
      fp.pads.forEach(function (p) {
        if (sel.pads.includes(p.name) && p.net) {
          netsSet.add(p.net);
        }
      });
    });
    BOARD.copper_initial.concat(BOARD.copper_routed_delta).forEach(function (c) {
      if (sel.copper.includes(c.id) && c.net) {
        netsSet.add(c.net);
      }
    });
    const modeTag =
      sel.source === "interactive_click" ? "interactive canvas selection" : "synced from trace step";
    selEl.innerHTML =
      `<div>mode: <code>${esc(modeTag)}</code> · footprints: <code>[${esc(sel.refs.join(", "))}]</code></div>` +
      `<div>pads: <code>[${esc(sel.pads.join(", "))}]</code> · other ids: <code>[${esc(sel.copper.join(", "))}]</code></div>` +
      `<div>nets: <code>[${esc(Array.from(netsSet).sort().join(", "))}]</code></div>`;
  }

  /* -- Right Column: MCP Wire JSON / Protocol / Schema --------------------- */

  function renderWireColumn() {
    const step = currentStep();
    const tabList = document.getElementById("wire-tab-list");
    const pane = document.getElementById("wire-pane-content");

    tabList.querySelectorAll(".tab-btn").forEach(function (btn) {
      const t = btn.getAttribute("data-wire-tab");
      btn.classList.toggle("active", t === state.wireTab);
    });

    const toolMeta = DATA.live_tools.find(function (t) {
      return t.name === step.tool;
    });

    if (state.wireTab === "wire") {
      const okBadge =
        step.response.ok === false
          ? `<span class="tag-pill accent-red">ok: false · ${esc(step.response.error.code)}</span>`
          : `<span class="tag-pill accent-cyan">ok: true · C-4 ${step.response.meta.timeout_s}s bound</span>`;
      pane.innerHTML =
        `<div class="wire-sublabel"><span>MCP Request · tools/call</span><span>${esc(step.spec_id)}</span></div>` +
        `<pre class="code-pane compact">${syntaxHighlightJson(step.request)}</pre>` +
        `<div class="wire-sublabel"><span>openkonnect Response Payload (Live Schema)</span>${okBadge}</div>` +
        `<pre class="code-pane">${syntaxHighlightJson(step.response)}</pre>`;
    } else if (state.wireTab === "protocol") {
      let stepperHtml = "";
      if (Array.isArray(step.response.steps)) {
        stepperHtml =
          `<div class="proto-card">` +
          `<div class="proto-card-head"><span>SES-06 7-Step Handoff Execution Record</span><span>${step.response.ok ? "CLEAN RELOAD" : "GUARDED STOP"}</span></div>` +
          `<div class="handoff-stepper">` +
          step.response.steps
            .map(function (s) {
              const extra = [];
              if (s.match_basis) extra.push(`match=${s.match_basis}`);
              if (s.file_changed != null) extra.push(`file_changed=${s.file_changed}`);
              if (s.snapshot_matched != null) extra.push(`snapshot_matched=${s.snapshot_matched}`);
              if (s.discarded_unsaved != null) extra.push(`discarded=${s.discarded_unsaved}`);
              if (s.reason) extra.push(s.reason);
              return (
                `<div class="handoff-row" data-outcome="${esc(s.outcome)}">` +
                `<span class="val-orange">#${s.step}</span>` +
                `<span>${esc(s.name)}</span>` +
                `<span class="val-cyan">${esc(s.outcome)}</span>` +
                `<span style="color:var(--fog-400)">${esc(extra.join(" · "))}</span>` +
                `</div>`
              );
            })
            .join("") +
          `</div></div>`;
      }
      const notesHtml = (step.protocol_notes || [])
        .map(function (n) {
          return (
            `<div class="proto-card">` +
            `<div class="proto-card-head"><span>${esc(n.title)}</span><span>${esc(n.contract || "")}</span></div>` +
            `<p>${esc(n.body)}</p>` +
            `</div>`
          );
        })
        .join("");
      pane.innerHTML = `<div class="protocol-cards">${stepperHtml}${notesHtml}</div>`;
    } else {
      const schemaObj = toolMeta
        ? {
            name: toolMeta.name,
            spec_id: toolMeta.spec_id,
            annotations: toolMeta.annotations,
            description: toolMeta.description,
            inputSchema: toolMeta.input_schema,
          }
        : { tool: step.tool };
      pane.innerHTML =
        `<div class="wire-sublabel"><span>Introspected FastMCP Tool Registration (src/openkonnect/server.py)</span><span>${esc(step.tool)}</span></div>` +
        `<pre class="code-pane" style="max-height:485px">${syntaxHighlightJson(schemaObj)}</pre>`;
    }
  }

  function renderSimulator() {
    renderTraceDeck();
    renderStepBar();
    renderLayerToolbar();
    renderPcbCanvas();
    renderWireColumn();
  }

  /* -- Searchable Capability Matrix ---------------------------------------- */

  function matchesCapability(cap) {
    if (state.capStatus !== "all" && cap.status !== state.capStatus) {
      return false;
    }
    if (state.capDomain !== "ALL" && cap.domain !== state.capDomain) {
      return false;
    }
    if (state.capBoundary !== "all" && cap.boundary !== state.capBoundary) {
      return false;
    }
    if (state.capSearch) {
      const q = state.capSearch.toLowerCase();
      const hay = [
        cap.id,
        cap.title,
        (cap.tools || []).join(" "),
        cap.status_label,
        cap.sub_status || "",
        cap.boundary,
        cap.purpose,
        cap.inputs,
        cap.outputs,
        cap.failure_modes,
        cap.kicad_tools,
        cap.kicad_version,
      ]
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) {
        return false;
      }
    }
    return true;
  }

  function renderCapabilityFilters() {
    const statusEl = document.getElementById("cap-status-filters");
    const statusDefs = [
      { key: "all", label: `All (${DATA.capabilities.length})` },
      { key: "live", label: `Live in Phase 0 (${DATA.counts.spec_live_entries})` },
      { key: "specified", label: `Specified (${DATA.counts.spec_specified_entries})` },
    ];
    statusEl.innerHTML = statusDefs
      .map(function (d) {
        const cls = state.capStatus === d.key ? "btn btn-cyan active" : "btn";
        return `<button type="button" class="${cls}" data-cap-status="${d.key}">${esc(d.label)}</button>`;
      })
      .join("");
    statusEl.querySelectorAll("button").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.capStatus = btn.getAttribute("data-cap-status");
        renderCapabilitySection();
      });
    });

    const domains = ["ALL", "SES", "SCH", "LAY", "PLC", "RTE", "REV", "MFG"];
    const domainEl = document.getElementById("cap-domain-filters");
    domainEl.innerHTML = domains
      .map(function (dom) {
        const count =
          dom === "ALL"
            ? DATA.capabilities.length
            : DATA.capabilities.filter(function (c) {
                return c.domain === dom;
              }).length;
        const cls = state.capDomain === dom ? "btn active" : "btn";
        const label = dom === "ALL" ? "All Domains" : `${dom} (${count})`;
        return `<button type="button" class="${cls}" data-cap-domain="${dom}">${esc(label)}</button>`;
      })
      .join("");
    domainEl.querySelectorAll("button").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.capDomain = btn.getAttribute("data-cap-domain");
        renderCapabilitySection();
      });
    });

    const boundaryEl = document.getElementById("cap-boundary-filters");
    const ipcCount = DATA.capabilities.filter(function (c) {
      return c.boundary === "ipc-live";
    }).length;
    const fileCount = DATA.capabilities.filter(function (c) {
      return c.boundary === "file-level";
    }).length;
    const bDefs = [
      { key: "all", label: "All Boundaries" },
      { key: "ipc-live", label: `ipc-live (${ipcCount})` },
      { key: "file-level", label: `file-level (${fileCount})` },
    ];
    boundaryEl.innerHTML = bDefs
      .map(function (d) {
        const cls = state.capBoundary === d.key ? "btn active" : "btn";
        return `<button type="button" class="${cls}" data-cap-boundary="${d.key}">${esc(d.label)}</button>`;
      })
      .join("");
    boundaryEl.querySelectorAll("button").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.capBoundary = btn.getAttribute("data-cap-boundary");
        renderCapabilitySection();
      });
    });
  }

  function renderCapabilityTable() {
    const filtered = DATA.capabilities.filter(matchesCapability);
    document.getElementById("cap-result-count").textContent =
      `Showing ${filtered.length} of ${DATA.capabilities.length} spec entries`;

    const tbody = document.getElementById("cap-tbody");
    if (filtered.length === 0) {
      tbody.innerHTML =
        `<tr><td colspan="6" class="mono" style="color:var(--fog-400);padding:18px 14px;">` +
        `No capability entries match the active filters.` +
        `</td></tr>`;
      return;
    }

    const rows = [];
    filtered.forEach(function (cap) {
      const expanded = state.expandedCapIds.has(cap.id);
      const statusBadge =
        cap.status === "live"
          ? `<span class="tag-pill accent-cyan">Live in Phase 0</span>`
          : `<span class="tag-pill">${esc(cap.status_label)}</span>`;
      const subBadge = cap.sub_status
        ? ` <span class="tag-pill ${cap.sub_status === "Out of scope" ? "accent-red" : "accent-orange"}">${esc(cap.sub_status)}</span>`
        : "";
      const boundaryBadge =
        cap.boundary === "ipc-live"
          ? `<span class="tag-pill accent-orange">ipc-live</span>`
          : `<span class="tag-pill">file-level</span>`;

      const toolLabel =
        cap.tools && cap.tools.length > 0 ? cap.tools.join(", ") : cap.clean_title;

      const shortKicad =
        cap.kicad_version && cap.kicad_version.length > 34
          ? `${cap.kicad_version.slice(0, 32)}…`
          : cap.kicad_version;

      rows.push(
        `<tr class="cap-row${expanded ? " expanded" : ""}" data-cap-id="${esc(cap.id)}">` +
          `<td class="cap-id">${expanded ? "▾" : "▸"} ${esc(cap.id)}</td>` +
          `<td class="cap-tool">${esc(toolLabel)}</td>` +
          `<td>${statusBadge}${subBadge}</td>` +
          `<td>${boundaryBadge}</td>` +
          `<td class="cap-kicad-ver" title="${esc(cap.kicad_version)}">${esc(shortKicad)}</td>` +
          `<td>${esc(cap.purpose)}</td>` +
          `</tr>`
      );

      if (expanded) {
        let liveSchemaCard = "";
        if (cap.mcp_tool) {
          const props = (cap.mcp_tool.input_schema && cap.mcp_tool.input_schema.properties) || {};
          const req = new Set((cap.mcp_tool.input_schema && cap.mcp_tool.input_schema.required) || []);
          const paramLines = Object.keys(props).map(function (pName) {
            const p = props[pName];
            const reqTag = req.has(pName) ? "required" : `default=${JSON.stringify(p.default ?? null)}`;
            return `${pName} (${reqTag})`;
          });
          const ann = cap.mcp_tool.annotations || {};
          liveSchemaCard =
            `<div class="cap-detail-card">` +
            `<h4>Registered Phase 0 MCP Schema (server.py)</h4>` +
            `<p class="mono">tool: <strong>${esc(cap.mcp_tool.name)}</strong> · readOnly=${ann.readOnlyHint} · destructive=${ann.destructiveHint}</p>` +
            `<p class="mono" style="margin-top:5px;color:var(--neon-orange)">args: ${esc(paramLines.length ? paramLines.join(", ") : "(none)")}</p>` +
            `<p style="margin-top:6px;color:var(--fog-400)">${esc(cap.mcp_tool.description)}</p>` +
            `</div>`;
        }

        rows.push(
          `<tr class="cap-detail-row">` +
            `<td colspan="6">` +
            `<div class="cap-detail-grid">` +
            liveSchemaCard +
            `<div class="cap-detail-card">` +
            `<h4>Inputs (${esc(cap.id)})</h4>` +
            `<p>${esc(cap.inputs || "None specified (contract or deferred entry).")}</p>` +
            `</div>` +
            `<div class="cap-detail-card">` +
            `<h4>Outputs & Provenance</h4>` +
            `<p>${esc(cap.outputs || cap.contract || "See purpose and notes.")}</p>` +
            `</div>` +
            `<div class="cap-detail-card">` +
            `<h4>Failure Modes & C-3 Error Contracts</h4>` +
            `<p>${esc(cap.failure_modes || "Enforces shared C-3 structured errors & C-4 time bounds.")}</p>` +
            `</div>` +
            `<div class="cap-detail-card">` +
            `<h4>kicad-tools Boundary & KiCad Notes</h4>` +
            `<p><strong>Class:</strong> ${esc(cap.raw_class)} (${esc(cap.boundary)}) · <strong>KiCad:</strong> ${esc(cap.kicad_version)} · <strong>kicad-tools:</strong> ${esc(cap.kicad_tools)}</p>` +
            (cap.notes ? `<p style="margin-top:6px;color:var(--fog-400)">${esc(cap.notes)}</p>` : "") +
            (cap.sources ? `<p class="mono" style="margin-top:6px;font-size:11px;color:var(--fog-400)">Sources: ${esc(cap.sources)} · From: ${esc(cap.from_ref)}</p>` : "") +
            `</div>` +
            `</div>` +
            `</td>` +
            `</tr>`
        );
      }
    });

    tbody.innerHTML = rows.join("");
    tbody.querySelectorAll(".cap-row").forEach(function (tr) {
      tr.addEventListener("click", function () {
        const id = tr.getAttribute("data-cap-id");
        if (state.expandedCapIds.has(id)) {
          state.expandedCapIds.delete(id);
        } else {
          state.expandedCapIds.add(id);
        }
        renderCapabilityTable();
      });
    });
  }

  function renderCapabilitySection() {
    renderCapabilityFilters();
    renderCapabilityTable();
  }

  /* -- Quickstart MCP Client Config Copy Box ------------------------------- */

  function renderConfigBox() {
    const tabsEl = document.getElementById("mcp-config-tabs");
    const cfg = DATA.mcp_configs[state.configIdx];

    tabsEl.innerHTML = DATA.mcp_configs
      .map(function (c, idx) {
        const active = idx === state.configIdx ? " active" : "";
        return `<button type="button" class="tab-btn${active}" data-cfg-idx="${idx}">${esc(c.label)}</button>`;
      })
      .join("");

    tabsEl.querySelectorAll(".tab-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.configIdx = Number(btn.getAttribute("data-cfg-idx"));
        renderConfigBox();
      });
    });

    document.getElementById("mcp-config-note").textContent = cfg.note;
    document.getElementById("mcp-config-pre").textContent = cfg.code;
  }

  /* -- Top-Level Event Wiring ---------------------------------------------- */

  function init() {
    document.getElementById("btn-step-prev").addEventListener("click", function () {
      if (state.stepIdx > 0) {
        state.stepIdx -= 1;
        state.userSelectionActive = false;
        state.inspected = null;
        renderSimulator();
      }
    });

    document.getElementById("btn-step-next").addEventListener("click", function () {
      const tr = currentTrace();
      if (state.stepIdx < tr.steps.length - 1) {
        state.stepIdx += 1;
        state.userSelectionActive = false;
        state.inspected = null;
        renderSimulator();
      }
    });

    document.getElementById("btn-frame-toggle").addEventListener("click", function () {
      state.frame = state.frame === "board" ? "file" : "board";
      renderLayerToolbar();
      renderPcbCanvas();
    });

    document.getElementById("btn-clear-sel").addEventListener("click", function () {
      state.userSelectionActive = false;
      state.userSelectedRefs.clear();
      state.userSelectedPads.clear();
      state.userSelectedCopper.clear();
      state.inspected = null;
      renderPcbCanvas();
    });

    const svg = document.getElementById("pcb-svg");
    svg.addEventListener("mousemove", function (ev) {
      const pt = svg.createSVGPoint();
      pt.x = ev.clientX;
      pt.y = ev.clientY;
      const ctm = svg.getScreenCTM();
      if (!ctm) {
        return;
      }
      const loc = pt.matrixTransform(ctm.inverse());
      document.getElementById("pcb-cursor-readout").textContent =
        `cursor: ${fmtCoord(loc.x, loc.y)}`;
    });

    document.querySelectorAll("#wire-tab-list .tab-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.wireTab = btn.getAttribute("data-wire-tab");
        renderWireColumn();
      });
    });

    const copyWireBtn = document.getElementById("btn-copy-wire");
    copyWireBtn.addEventListener("click", function () {
      const step = currentStep();
      const payload =
        state.wireTab === "wire"
          ? JSON.stringify({ request: step.request, response: step.response }, null, 2)
          : JSON.stringify(step.response, null, 2);
      copyText(payload, copyWireBtn, "Copy JSON");
    });

    const searchInput = document.getElementById("cap-search");
    searchInput.addEventListener("input", function () {
      state.capSearch = searchInput.value.trim();
      renderCapabilityTable();
    });

    const copyCfgBtn = document.getElementById("btn-copy-config");
    copyCfgBtn.addEventListener("click", function () {
      const cfg = DATA.mcp_configs[state.configIdx];
      copyText(cfg.code, copyCfgBtn, "Copy Config");
    });

    renderSimulator();
    renderCapabilitySection();
    renderConfigBox();
  }

  init();
})();
