// Demo mode (see next.config.ts): every read comes from the snapshot in public/demo/data/,
// at the same path as the API route; every action is refused with DEMO_READ_ONLY.

export const DEMO = process.env.DEMO_MODE === "1";

export const DEMO_READ_ONLY =
  "This is a read-only demo, so buttons that change anything are turned off. "
  + "In the real app this records your decision and the workers carry on from there.";

/** "/api/stories/1/posts" -> "/demo/data/stories/1/posts.json" */
export function demoPath(apiPath: string): string {
  return `/demo/data/${apiPath.replace(/^\/api\//, "").split("?")[0]}.json`;
}

export interface DemoMeta { exported_at: string; stories: number[] }
