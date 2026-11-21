import type { NormalizedRect, PaintingLayers, PortraitOverlay } from "./portraitCrop.js";

const VERTEX = `
attribute vec2 a_position;
varying vec2 uv;
void main() {
  gl_Position = vec4(a_position, 0.0, 1.0);
  uv = vec2(0.5 + a_position.x * 0.5, 0.5 - a_position.y * 0.5);
}
`;

const FRAGMENT = `
precision highp float;
varying vec2 uv;
uniform sampler2D photo;
uniform sampler2D atlas;
uniform sampler2D video;
uniform vec4 videoRect;
uniform vec4 regions[3];
uniform vec3 pose;
uniform vec4 rig; // pivot x/y, shoulder y, vertical face span in photo coordinates
uniform vec2 atlasSize;

vec2 atlasUv(vec2 p, float halfOffset) {
  float pixel = 0.5 / atlasSize.x;
  return vec2(0.5 * clamp(p.x, pixel, 1.0 - pixel) + halfOffset, p.y);
}
vec2 matte(vec2 p) {
  if (p.x < 0.0 || p.x > 1.0 || p.y < 0.0 || p.y > 1.0) return vec2(0.0);
  return texture2D(atlas, atlasUv(p, 0.0)).rg;
}
vec3 plate(vec2 p, vec2 m, vec3 original) {
  if (m.y <= 0.0) return original;
  return texture2D(atlas, atlasUv(p, 0.5)).rgb / m.y;
}
float patchWeight(vec2 p, vec4 area) {
  vec2 edge = min(p - area.xy, area.xy + area.zw - p);
  vec2 pixels = edge * atlasSize;
  float feather = min(6.0, min(area.z * atlasSize.x, area.w * atlasSize.y) * 0.11);
  return smoothstep(0.0, max(feather, 0.5), min(pixels.x, pixels.y));
}
vec3 animatedPhoto(vec2 p, vec3 original) {
  float patch = max(patchWeight(p, regions[0]), max(patchWeight(p, regions[1]), patchWeight(p, regions[2])));
  if (patch == 0.0) return original;
  return mix(original, texture2D(video, videoRect.xy + p * videoRect.zw).rgb, patch);
}
void main() {
  float aspect = atlasSize.y / atlasSize.x;
  vec2 pivot = rig.xy;
  float faceHeight = rig.w;
  vec2 relative = vec2(uv.x - pivot.x, (uv.y - pivot.y) * aspect);
  float head = 1.0 - smoothstep(pivot.y - faceHeight * 0.24, rig.z + faceHeight * 0.22, uv.y);
  float shoulder = smoothstep(pivot.y - faceHeight * 0.15, rig.z, uv.y)
    * (1.0 - smoothstep(rig.z + faceHeight * 0.2, rig.z + faceHeight * 0.9, uv.y));
  vec2 displacement = head * vec2(-pose.x * relative.y, pose.x * relative.x / aspect + pose.y * faceHeight * 0.09);
  displacement.y += pose.z * shoulder * faceHeight * 0.05;
  float pixels = length(displacement * atlasSize);
  if (pixels < 0.04) discard;
  // Keep any newly exposed strip within the prepared background band.
  displacement *= min(1.0, 10.0 / pixels);
  vec2 source = uv - displacement;
  vec2 fixedMatte = matte(uv);
  vec2 sourceMatte = matte(source);
  if (fixedMatte.x == 0.0 && sourceMatte.x == 0.0) discard;

  vec3 original = texture2D(photo, uv).rgb;
  vec3 staticBg = plate(uv, fixedMatte, original);
  vec3 sourcePhoto = texture2D(photo, source).rgb;
  vec3 painted = animatedPhoto(source, sourcePhoto);
  vec3 premul = clamp(painted - (1.0 - sourceMatte.x) * plate(source, sourceMatte, sourcePhoto), 0.0, sourceMatte.x);
  vec3 composite = premul + (1.0 - sourceMatte.x) * staticBg;
  float transition = smoothstep(0.04, 0.85, pixels);
  gl_FragColor = vec4(composite, transition);
}
`;

function compile(gl: WebGLRenderingContext, type: number, source: string): WebGLShader {
  const shader = gl.createShader(type);
  if (!shader) throw new Error("Unable to create painting shader");
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (gl.getShaderParameter(shader, gl.COMPILE_STATUS)) return shader;
  const log = gl.getShaderInfoLog(shader);
  gl.deleteShader(shader);
  throw new Error(log ?? "Painting shader failed");
}

function rectangle(rect?: NormalizedRect): number[] {
  return rect ? [rect.x, rect.y, rect.width, rect.height] : [0, 0, 0, 0];
}

export function createPaintingCompositor(
  canvas: HTMLCanvasElement, image: HTMLImageElement, atlas: HTMLImageElement,
  layers: PaintingLayers, overlay: PortraitOverlay,
) {
  const gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: false });
  if (!gl) throw new Error("Painting layers require WebGL");
  const maxTexture: number = gl.getParameter(gl.MAX_TEXTURE_SIZE);
  if (Math.max(image.naturalWidth, image.naturalHeight) > maxTexture
    || atlas.naturalWidth !== layers.width * 2 || atlas.naturalHeight !== layers.height) {
    throw new Error("Invalid painting layer image size");
  }
  const program = gl.createProgram();
  const vertices = gl.createBuffer();
  if (!program || !vertices) throw new Error("Unable to allocate painting shader buffers");
  const vertex = compile(gl, gl.VERTEX_SHADER, VERTEX);
  const fragment = compile(gl, gl.FRAGMENT_SHADER, FRAGMENT);
  gl.attachShader(program, vertex);
  gl.attachShader(program, fragment);
  gl.linkProgram(program);
  gl.deleteShader(vertex);
  gl.deleteShader(fragment);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program) ?? "Painting link failed");
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, vertices);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const position = gl.getAttribLocation(program, "a_position");
  gl.enableVertexAttribArray(position);
  gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
  const texture = (unit: number, name: string, initial?: TexImageSource) => {
    const tex = gl.createTexture();
    if (!tex) throw new Error("Unable to allocate painting texture");
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    if (initial) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, initial);
    gl.uniform1i(gl.getUniformLocation(program, name), unit);
    return tex;
  };
  const local = texture(0, "photo", image);
  gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
  const matte = texture(1, "atlas", atlas);
  gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.BROWSER_DEFAULT_WEBGL);
  const rtc = texture(2, "video");
  gl.uniform4fv(gl.getUniformLocation(program, "videoRect"), rectangle(overlay.source));
  gl.uniform4fv(gl.getUniformLocation(program, "regions[0]"),
    new Float32Array([0, 1, 2].flatMap((i) => rectangle(overlay.regions?.[i]))));
  gl.uniform4f(gl.getUniformLocation(program, "rig"), layers.pivotX, layers.pivotY, layers.shoulderY, overlay.face.height);
  gl.uniform2f(gl.getUniformLocation(program, "atlasSize"), layers.width, layers.height);
  const pose = gl.getUniformLocation(program, "pose");
  const scale = Math.min(1, 2048 / Math.max(image.naturalWidth, image.naturalHeight));
  canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
  canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
  gl.viewport(0, 0, canvas.width, canvas.height);
  gl.clearColor(0, 0, 0, 0);

  return {
    draw(video: HTMLVideoElement, motion: readonly [number, number, number]) {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, video);
      gl.uniform3f(pose, ...motion);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    },
    close() {
      for (const tex of [local, matte, rtc]) gl.deleteTexture(tex);
      gl.deleteBuffer(vertices);
      gl.deleteProgram(program);
    },
  };
}
