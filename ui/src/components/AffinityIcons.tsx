/**
 * Clean circular Affinity-style network schematic SVG icons for Layer 3 diagrams.
 *
 * Geometric icon style inspired by and adapted from ecceman/affinity
 * (https://github.com/ecceman/affinity, licensed under the Unlicense / Public Domain).
 */

import type { ReactNode } from 'react';

export type AffinityIconKind =
  | 'cloud'
  | 'firewall'
  | 'dhcp'
  | 'ap'
  | 'router'
  | 'switch'
  | 'workstation'
  | 'server'
  | 'fabric';

export type SchematicTheme = 'dark' | 'light';

const STATUS_FILL: Record<string, string> = {
  up: '#22c55e',
  degraded: '#f59e0b',
  down: '#ef4444',
  unknown: '#94a3b8',
};

export interface AffinityPalette {
  canvasBg: string;
  canvasBorder: string;
  iconBg: string;
  iconStroke: string;
  iconAccent: string;
  busSolid: string;
  busDashed: string;
  busDashedGuest: string;
  busDashedAirgap: string;
  busL2: string;
  wire: string;
  wireAirgap: string;
  comboFill: string;
  comboStroke: string;
  labelPrimary: string;
  labelSecondary: string;
  labelMuted: string;
  pillBg: string;
  pillBorder: string;
}

export function getSchematicPalette(theme: SchematicTheme): AffinityPalette {
  if (theme === 'light') {
    return {
      canvasBg: '#ffffff',
      canvasBorder: '#cbd5e1',
      iconBg: '#ffffff',
      iconStroke: '#2D67B9',
      iconAccent: '#1d4ed8',
      busSolid: '#262b33',
      busDashed: '#262b33',
      busDashedGuest: '#be123c',
      busDashedAirgap: '#b45309',
      busL2: '#4f46e5',
      wire: '#7d889a',
      wireAirgap: '#d97706',
      comboFill: '#ffffff',
      comboStroke: '#1e293b',
      labelPrimary: '#0f172a',
      labelSecondary: '#334155',
      labelMuted: '#64748b',
      pillBg: '#f8fafc',
      pillBorder: '#cbd5e1',
    };
  }
  return {
    canvasBg: '#090f1d',
    canvasBorder: '#1e293b',
    iconBg: '#0f172a',
    iconStroke: '#60a5fa',
    iconAccent: '#38bdf8',
    busSolid: '#cbd5e1',
    busDashed: '#94a3b8',
    busDashedGuest: '#fb7185',
    busDashedAirgap: '#f59e0b',
    busL2: '#818cf8',
    wire: '#64748b',
    wireAirgap: '#f59e0b',
    comboFill: '#0f172a',
    comboStroke: '#64748b',
    labelPrimary: '#f1f5f9',
    labelSecondary: '#cbd5e1',
    labelMuted: '#94a3b8',
    pillBg: '#0f172a',
    pillBorder: '#334155',
  };
}

/**
 * Renders an Affinity-style circular icon centered at (cx, cy) with diameter `size`.
 * Internally uses a 300x300 coordinate space scaled cleanly to `size`.
 */
export function AffinityIcon({
  kind,
  cx,
  cy,
  size = 42,
  theme = 'dark',
  status,
  selected = false,
  colorOverride,
}: {
  kind: AffinityIconKind;
  cx: number;
  cy: number;
  size?: number;
  theme?: SchematicTheme;
  status?: string;
  selected?: boolean;
  colorOverride?: string;
}) {
  const palette = getSchematicPalette(theme);
  const fg = colorOverride ?? (selected ? palette.iconAccent : palette.iconStroke);
  const bg = palette.iconBg;
  const scale = size / 300;
  const tx = cx - size / 2;
  const ty = cy - size / 2;

  let glyph: ReactNode = null;

  switch (kind) {
    case 'router':
      // Exact 4-way router arrows path from Affinity (Unlicense)
      glyph = (
        <g transform="matrix(0.852016,0,0,0.852016,41.581,41.4926)">
          <path
            d="M138.458,152.273L138.458,202.269L158.915,181.814L158.846,213.18L127.346,244.68L95.912,213.245L95.912,181.769L116.43,202.287L116.43,152.415L138.458,152.273ZM194.491,116.43L244.364,116.43L244.505,138.458L194.509,138.458L214.964,158.915L183.599,158.846L152.099,127.346L183.533,95.912L215.009,95.912L194.491,116.43ZM70.967,158.915L39.49,158.915L60.009,138.397L10.136,138.397L9.994,116.369L59.99,116.369L39.536,95.912L70.901,95.981L102.401,127.481L70.967,158.915ZM116.369,102.434L116.369,52.438L95.912,72.893L95.981,41.527L127.481,10.028L158.915,41.462L158.915,72.938L138.397,52.42L138.397,102.292L116.369,102.434Z"
            fill={fg}
          />
        </g>
      );
      break;

    case 'firewall':
      // Exact 3-row brick-wall firewall path from Affinity (Unlicense)
      glyph = (
        <g transform="matrix(0.871548,0,0,0.871548,19.2704,19.2678)">
          <path
            d="M94.046,180.962L94.046,224.945L49.98,224.945L49.98,180.962L94.046,180.962ZM250.015,224.945L206.001,224.945L206.001,180.962L250.015,180.962L250.015,224.945ZM194.058,224.945L105.988,224.945L105.988,180.962L194.058,180.962L194.058,224.945ZM144.029,130.929L144.029,169.019L49.98,169.019L49.98,130.929L144.029,130.929ZM250.015,169.019L155.971,169.019L155.971,130.929L250.015,130.929L250.015,169.019ZM94.046,118.987L49.98,118.987L49.98,75.055L94.046,75.055L94.046,118.987ZM194.058,75.055L194.058,118.987L105.988,118.987L105.988,75.055L194.058,75.055ZM250.015,118.987L206.001,118.987L206.001,75.055L250.015,75.055L250.015,118.987Z"
            fill={fg}
          />
        </g>
      );
      break;

    case 'workstation':
      // Exact monitor/workstation path from Affinity (Unlicense)
      glyph = (
        <g transform="matrix(0.796862,0,0,0.796862,30.4729,37.1879)">
          <path
            d="M216.943,234.5C216.943,230.502 213.697,227.257 209.7,227.257L90.3,227.257C86.303,227.257 83.057,230.502 83.057,234.5C83.057,238.497 86.303,241.743 90.3,241.743L209.7,241.743C213.697,241.743 216.943,238.497 216.943,234.5ZM250.015,71.91C250.015,63.45 243.146,56.581 234.686,56.581L65.308,56.581C56.848,56.581 49.98,63.45 49.98,71.91L49.98,185.253C49.98,193.713 56.848,200.581 65.308,200.581L234.686,200.581C243.146,200.581 250.015,193.713 250.015,185.253L250.015,71.91ZM235.604,71.402L65.604,71.402L65.604,185.402L235.604,185.402L235.604,71.402Z"
            fill={fg}
          />
        </g>
      );
      break;

    case 'cloud':
      // Clean Affinity outline cloud
      glyph = (
        <path
          d="M93,205 L208,205 C231,205 249,187 249,165 C249,145 234,129 215,126 C210,94 183,70 150,70 C117,70 90,94 85,126 C66,129 51,145 51,165 C51,187 69,205 93,205 Z"
          fill="none"
          stroke={fg}
          strokeWidth={17}
          strokeLinejoin="round"
        />
      );
      break;

    case 'dhcp':
      glyph = (
        <text
          x={150}
          y={174}
          textAnchor="middle"
          fill={fg}
          fontSize={76}
          fontWeight={800}
          fontFamily="ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
          letterSpacing="-1"
        >
          DHCP
        </text>
      );
      break;

    case 'ap':
      // Clean Affinity wireless access point tower + symmetric radio arcs
      glyph = (
        <g fill="none" stroke={fg} strokeLinecap="round" strokeLinejoin="round">
          <circle cx={150} cy={138} r={16} fill={fg} stroke="none" />
          <line x1={150} y1={150} x2={150} y2={234} strokeWidth={18} />
          <line x1={124} y1={234} x2={176} y2={234} strokeWidth={16} />
          {/* Inner waves */}
          <path d="M114,104 A50,50 0 0,0 114,172" strokeWidth={15} />
          <path d="M186,104 A50,50 0 0,1 186,172" strokeWidth={15} />
          {/* Outer waves */}
          <path d="M84,76 A90,90 0 0,0 84,200" strokeWidth={15} />
          <path d="M216,76 A90,90 0 0,1 216,200" strokeWidth={15} />
        </g>
      );
      break;

    case 'switch':
      // Classic Affinity 4-arrow L2/L3 switch
      glyph = (
        <g fill={fg}>
          {/* Top-right arrow */}
          <path d="M90,96 L186,96 L186,74 L232,107 L186,140 L186,118 L90,118 Z" />
          {/* Bottom-left arrow */}
          <path d="M210,182 L114,182 L114,160 L68,193 L114,226 L114,204 L210,204 Z" />
        </g>
      );
      break;

    case 'server':
      // Clean Affinity 3-blade server/controller icon
      glyph = (
        <g>
          {[76, 132, 188].map((y) => (
            <g key={y}>
              <rect
                x={74}
                y={y}
                width={152}
                height={38}
                rx={8}
                fill="none"
                stroke={fg}
                strokeWidth={14}
              />
              <circle cx={102} cy={y + 19} r={7} fill={fg} />
              <line
                x1={128}
                y1={y + 19}
                x2={200}
                y2={y + 19}
                stroke={fg}
                strokeWidth={11}
                strokeLinecap="round"
              />
            </g>
          ))}
        </g>
      );
      break;

    case 'fabric':
      // Clean audio/isolated L2 fabric waveform
      glyph = (
        <g stroke={fg} strokeWidth={18} strokeLinecap="round">
          <line x1={78} y1={134} x2={78} y2={166} />
          <line x1={114} y1={98} x2={114} y2={202} />
          <line x1={150} y1={72} x2={150} y2={228} />
          <line x1={186} y1={104} x2={186} y2={196} />
          <line x1={222} y1={130} x2={222} y2={170} />
        </g>
      );
      break;
  }

  const statusColor = status ? STATUS_FILL[status] : undefined;

  return (
    <g>
      {selected && (
        <circle
          cx={cx}
          cy={cy}
          r={size / 2 + 5}
          fill="none"
          stroke={palette.iconAccent}
          strokeWidth={2.5}
          opacity={0.75}
        />
      )}
      <g transform={`translate(${tx}, ${ty}) scale(${scale})`}>
        <circle cx={150} cy={150} r={146} fill={bg} />
        <circle cx={150} cy={150} r={142} fill="none" stroke={fg} strokeWidth={18} />
        {glyph}
      </g>
      {statusColor && (
        <circle
          cx={cx + size * 0.36}
          cy={cy + size * 0.36}
          r={4.5}
          fill={statusColor}
          stroke={palette.canvasBg}
          strokeWidth={1.6}
        />
      )}
    </g>
  );
}
