import React, { useEffect, useMemo, useRef } from 'react';
import CytoscapeComponent from 'react-cytoscapejs';
import { useAircraftMenu } from './AircraftMenu';
import { formatCompactDroneIdentity } from '../utilities/missionIdentityUtils';
import { getPlotThemeColors } from '../utilities/plotThemeColors';
import '../styles/DroneGraph.css';
import '../styles/SwarmFormation3D.css';

function buildGraphElements(drones, aircraftLabels = {}, selectedId, relationships) {
  const branch = (id) => relationships?.upstream.has(id) ? 'is-upstream'
    : relationships?.downstream.has(id) ? 'is-downstream' : '';
  const nodes = drones.map((drone) => ({
    classes: drone.hw_id === selectedId ? 'is-selected' : branch(drone.hw_id),
    data: (() => {
      const compactIdentity = formatCompactDroneIdentity(drone.pos_id, drone.hw_id, `H${drone.hw_id}`);
      const primaryLabel = String(drone.alias || drone.callsign || '').trim();
      const label = aircraftLabels[String(drone.hw_id)] || (primaryLabel && primaryLabel !== compactIdentity
        ? `${primaryLabel}\n${compactIdentity}`
        : compactIdentity);

      return {
        id: String(drone.hw_id),
        label: drone.role === 'topLeader' ? `★\n${label}` : label,
        role: drone.role,
        warningState: drone.hasWarnings ? 'attention' : 'clear',
        roleSwapState: drone.isRoleSwap ? 'swap' : 'native',
      };
    })(),
  }));

  const edges = drones
    .filter((drone) => drone.follow !== '0' && drone.followTargetExists && drone.follow !== drone.hw_id)
    .map((drone) => ({
      classes: drone.hw_id === selectedId ? 'is-upstream' : branch(drone.hw_id),
      data: {
        id: `${drone.follow}-${drone.hw_id}`,
        source: drone.follow,
        target: drone.hw_id,
        frame: drone.frame,
      },
    }));

  return [...nodes, ...edges];
}

function DroneGraph({ swarmData, selectedDroneId, onSelectDrone, active = true, aircraftLabels, relationships }) {
  const menu = useAircraftMenu();
  const cyRef = useRef(null);
  const topologyRef = useRef('');
  const themeColors = getPlotThemeColors();

  const graphElements = useMemo(
    () => buildGraphElements(swarmData, aircraftLabels, String(selectedDroneId), relationships),
    [swarmData, aircraftLabels, selectedDroneId, relationships],
  );
  const topology = swarmData.map((drone) => `${drone.hw_id}:${drone.follow}`).sort().join(',');

  useEffect(() => {
    if (!active) return undefined;
    const frame = requestAnimationFrame(() => cyRef.current?.resize());
    return () => cancelAnimationFrame(frame);
  }, [active]);

  useEffect(() => {
    const cy = cyRef.current;
    // The relationship layout changes when a branch changes. Geometry edits
    // and label toggles retain the operator's zoom and camera position.
    if (!cy || !active || topologyRef.current === topology) return undefined;
    topologyRef.current = topology;
    const topLeaderIds = swarmData
      .filter((drone) => drone.role === 'topLeader')
      .map((drone) => drone.hw_id);
    cy.layout({
      name: 'breadthfirst',
      directed: true,
      padding: 24,
      spacingFactor: 1.15,
      animate: false,
      fit: true,
      roots: topLeaderIds,
    }).run();

    cy.fit(undefined, 36);

    return undefined;
  }, [active, topology, swarmData]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy || !active) return undefined;
    const handleTap = (event) => { if (!menu.active) onSelectDrone(event.target.id()); };
    const handleContextMenu = (event) => {
      const originalEvent = event.originalEvent;
      if (!originalEvent) return;
      const touch = originalEvent.changedTouches?.[0];
      if (event.type === 'taphold' && !touch) return;
      menu.open(event.target.id(), touch ? {
        clientX: touch.clientX, clientY: touch.clientY, target: originalEvent.target,
      } : originalEvent);
    };
    cy.on('tap', 'node', handleTap);
    cy.on('cxttap taphold', 'node', handleContextMenu);
    return () => {
      cy.removeListener('tap', 'node', handleTap);
      cy.removeListener('cxttap taphold', 'node', handleContextMenu);
    };
  }, [active, menu, onSelectDrone]);

  const stylesheet = [
    {
      selector: 'node',
      style: {
        'shape': 'ellipse',
        'width': 70,
        'height': 70,
        'background-color': themeColors.primary,
        'border-width': 2,
        'border-color': themeColors.primaryHover,
        'label': 'data(label)',
        'font-size': 11,
        'font-weight': 700,
        'text-valign': 'center',
        'text-halign': 'center',
        'text-wrap': 'wrap',
        'text-max-width': 66,
        'color': themeColors.textInverse,
        'transition-property': 'background-color, border-color, border-width, width, height',
        'transition-duration': '0ms',
      },
    },
    {
      selector: 'node[role = "topLeader"]',
      style: {
        'shape': 'rectangle',
        'width': 84,
        'height': 64,
        'background-color': themeColors.success,
        'border-color': themeColors.success,
      },
    },
    {
      selector: 'node[role = "relayLeader"]',
      style: {
        'shape': 'hexagon',
        'background-color': themeColors.warning,
        'border-color': themeColors.warning,
        'color': themeColors.text,
      },
    },
    {
      selector: 'node[warningState = "attention"]',
      style: {
        'border-width': 4,
        'border-color': themeColors.danger,
      },
    },
    {
      selector: 'node[roleSwapState = "swap"]',
      style: {
        'border-style': 'dashed',
      },
    },
    {
      selector: 'edge',
      style: {
        'curve-style': 'bezier',
        'width': 3,
        'line-color': themeColors.muted,
        'target-arrow-color': themeColors.muted,
        'target-arrow-shape': 'triangle',
        'arrow-scale': 1.1,
      },
    },
    {
      selector: 'edge[frame = "body"]',
      style: {
        'line-style': 'dashed',
        'line-color': themeColors.warning,
        'target-arrow-color': themeColors.warning,
      },
    },
    {
      selector: 'node.is-selected',
      style: {
        'width': 92,
        'height': 92,
        'border-width': 6,
        'border-color': themeColors.primary,
        'overlay-color': themeColors.primary,
        'overlay-opacity': 0.08,
      },
    },
    {
      selector: 'node.is-upstream',
      style: {
        'border-color': themeColors.primary,
        'border-width': 4,
      },
    },
    {
      selector: 'edge.is-upstream',
      style: {
        'line-color': themeColors.primary,
        'target-arrow-color': themeColors.primary,
        'width': 5,
      },
    },
    {
      selector: 'node.is-downstream',
      style: {
        'border-color': themeColors.accent,
        'border-width': 4,
      },
    },
    {
      selector: 'edge.is-downstream',
      style: {
        'line-color': themeColors.accent,
        'target-arrow-color': themeColors.accent,
        'width': 5,
        'line-style': 'dashed',
      },
    },
    {
      selector: 'node, edge',
      style: {
        'opacity': 0.95,
      },
    },
  ];

  return (
    <div className="swarm-graph-shell">
      <div className="swarm-formation-tools" role="toolbar" aria-label="Relationship view controls">
        <button type="button" onClick={() => cyRef.current?.fit(undefined, 36)}>Fit</button>
        <button type="button" aria-label="Zoom relationship view in" onClick={() => {
          const cy = cyRef.current; if (cy) cy.zoom(Math.min(cy.maxZoom(), cy.zoom() * 1.25));
        }}>+</button>
        <button type="button" aria-label="Zoom relationship view out" onClick={() => {
          const cy = cyRef.current; if (cy) cy.zoom(Math.max(cy.minZoom(), cy.zoom() / 1.25));
        }}>−</button>
        <span>Relationships · not distance</span>
      </div>
      <CytoscapeComponent
        cy={(cy) => {
          cyRef.current = cy;
        }}
        elements={graphElements}
        layout={{ name: 'preset' }}
        stylesheet={stylesheet}
        style={{ width: '100%', height: '420px' }}
        autoungrabify={true}
        minZoom={0.3}
        maxZoom={2.4}
      />
    </div>
  );
}

export default DroneGraph;
