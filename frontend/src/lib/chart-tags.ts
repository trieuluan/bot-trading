export function placeChartTags<Tag extends { y: number }>(
  tags: Tag[],
  height: number,
  gap = 46,
) {
  const top = 14;
  const bottom = Math.max(top, height - 52);
  if (bottom < top) return [];
  const capacity = Math.max(1, Math.floor((bottom - top) / gap) + 1);
  const sorted = tags
    .filter((tag) => Number.isFinite(tag.y) && tag.y >= -20 && tag.y <= height + 20)
    .sort((left, right) => left.y - right.y);
  const result: (Tag & { displayY: number; column: number })[] = [];
  for (let start = 0; start < sorted.length; start += capacity) {
    const column = sorted.slice(start, start + capacity).map((tag) => ({
      ...tag,
      displayY: Math.max(top, Math.min(bottom, tag.y)),
      column: Math.floor(start / capacity),
    }));
    for (let index = 1; index < column.length; index++) {
      column[index].displayY = Math.max(
        column[index].displayY,
        column[index - 1].displayY + gap,
      );
    }
    if (column.length) {
      column[column.length - 1].displayY = Math.min(
        column[column.length - 1].displayY,
        bottom,
      );
      for (let index = column.length - 2; index >= 0; index--) {
        column[index].displayY = Math.min(
          column[index].displayY,
          column[index + 1].displayY - gap,
        );
      }
    }
    result.push(...column);
  }
  return result;
}

export function clusterEntryTags<Tag extends { id: string; y: number }>(
  tags: Tag[],
  height: number,
  gap = 44,
) {
  const clusters: (Tag & { members: Tag[] })[] = [];
  for (const tag of [...tags]
    .filter((item) => Number.isFinite(item.y) && item.y >= 8 && item.y <= height - 24)
    .sort((left, right) => left.y - right.y)) {
    const cluster = clusters.find((item) => Math.abs(tag.y - item.y) < gap);
    if (cluster) cluster.members.push(tag);
    else clusters.push({ ...tag, members: [tag] });
  }
  return placeChartTags(clusters, height, gap + 4);
}
