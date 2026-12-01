import type { MetadataRoute } from "next";

const SITE_URL = "https://aqlyra-ai.vercel.app";

/**
 * Only public product pages are eligible for discovery. Private workspace
 * pages remain crawlable for their noindex metadata but are not indexed.
 */
export default function robots(): MetadataRoute.Robots {
  return {
    rules: {
      userAgent: "*",
      allow: "/",
      disallow: "/api/",
    },
    sitemap: SITE_URL + "/sitemap.xml",
  };
}
