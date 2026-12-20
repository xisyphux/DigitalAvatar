export interface PresentationVideoDirective {
  slide: number;
  path: string;
  audio?: true;
}

/** Local paths written literally in SKILL.md. In particular, UNC and URL input is outside this format. */
export function isPresentationVideoPath(file: string): boolean {
  if (file.length > 1024 || !/\.mp4$/i.test(file)) return false;
  const local = /^(?:\/(?![\\/])|~[\\/](?![\\/])|[A-Za-z]:[\\/](?![\\/]))/.exec(file);
  return Boolean(local && !/[:*?"<>|\x00-\x1f]/.test(file.slice(local[0].length)));
}

/** Only visible, standalone directives in the Markdown body opt a file into local playback. */
export function presentationVideoDirectives(body: string): PresentationVideoDirective[] {
  const videos: PresentationVideoDirective[] = [];
  let fence: string | undefined;
  let comment = false;
  for (const line of body.split(/\r?\n/)) {
    if (!fence && (comment || line.includes("<!--"))) {
      if (line.includes("-->")) comment = line.lastIndexOf("<!--") > line.lastIndexOf("-->");
      else comment = true;
      continue;
    }
    const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (marker?.[1]) {
      if (!fence) fence = marker[1];
      else if (marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2]?.trim()) fence = undefined;
      continue;
    }
    if (fence) continue;
    const match = /^PPT 视频[：:][ \t]*([1-9][0-9]{0,2})[ \t]+(?:(有声)[ \t]+)?(.+)$/.exec(line);
    const file = match?.[3]?.trim().normalize("NFC");
    const slide = Number(match?.[1]);
    if (file && slide <= 300 && isPresentationVideoPath(file)) {
      videos.push({ slide, path: file, ...(match?.[2] ? { audio: true as const } : {}) });
    }
  }
  return videos;
}
