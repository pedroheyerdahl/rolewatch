import { dotOrbitFragmentShader } from '@paper-design/shaders';

// Keep Paper's orbit and shading, and measure hover from each dot's moving center.
// The upstream source is pinned in package.json. Fail visibly if its patch points change.
const changes: [string, string][] = [
  [
    'uniform float u_time;',
    `uniform float u_time;
uniform vec2 u_resolution;
uniform float u_pixelRatio;
uniform vec2 u_pointer;
uniform vec4 u_hoverColors[3];`,
  ],
  [
    'vec3 voronoiShape(vec2 uv, float time)',
    'vec3 voronoiShape(vec2 uv, float time, out vec2 offset)',
  ],
  ['vec2 randomizer = vec2(0.);', 'vec2 randomizer = vec2(0.);\n  offset = vec2(0.);'],
  ['randomizer = rand;', 'randomizer = rand;\n        offset = tileOffset + cellCenter - f_uv;'],
  [
    'vec3 voronoi = voronoiShape(shape_uv, t) + 1e-4;',
    `vec2 offset;
  vec3 voronoi = voronoiShape(shape_uv, t, offset) + 1e-4;
  vec2 unitsPerPixel = vec2(dFdx(shape_uv.x), dFdy(shape_uv.y));
  highp vec2 center = gl_FragCoord.xy + offset / unitsPerPixel;
  float distanceToPointer = length(center - u_pointer * u_resolution) / u_pixelRatio;
  float hover = 1. - smoothstep(0., 105., distanceToPointer);`,
  ],
  [
    'float radius = .25 * u_size - .5 * u_sizeRange * voronoi[2];',
    'float radius = .25 * u_size - .5 * u_sizeRange * voronoi[2] + .07 * hover;',
  ],
  [
    'vec3 color = gradient.rgb * dots;',
    `vec4 hoverColor = mix(u_hoverColors[0], u_hoverColors[1], min(1., 2. * hover));
  hoverColor = mix(hoverColor, u_hoverColors[2], max(0., 2. * hover - 1.));
  gradient = mix(gradient, hoverColor, .65 * hover);
  vec3 color = gradient.rgb * dots;`,
  ],
];

export const interactiveDotOrbit = changes.reduce((source, [target, replacement]) => {
  if (!source.includes(target)) throw new Error(`Paper Dot Orbit no longer contains ${target}`);
  return source.replace(target, replacement);
}, dotOrbitFragmentShader);
