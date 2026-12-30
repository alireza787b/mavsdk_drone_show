import { useEffect, useState } from 'react';

export default function useFleetMapPaths(positions) {
  const [paths, setPaths] = useState({});
  useEffect(() => {
    setPaths(previous => {
      let changed = false;
      const next = { ...previous };
      positions.forEach(({ id, position }) => {
        const prior = next[id] || [];
        const last = prior[prior.length - 1];
        if (last && last.every((value, index) => value === position[index])) return;
        next[id] = [...prior, position].slice(-180);
        changed = true;
      });
      return changed ? next : previous;
    });
  }, [positions]);
  return paths;
}
