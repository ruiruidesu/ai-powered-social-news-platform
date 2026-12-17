// Demo mode (see next.config.ts): the API is replaced by a replay of the snapshot in public/demo/data/
// (see demoReplay.ts), stored at the same paths as the API routes.

export const DEMO = process.env.DEMO_MODE === "1";

/** "/api/stories/1/posts" -> "/demo/data/stories/1/posts.json" */
export function demoPath(apiPath: string): string {
  return `/demo/data/${apiPath.replace(/^\/api\//, "").split("?")[0]}.json`;
}

export interface DemoMeta { exported_at: string; stories: number[] }
