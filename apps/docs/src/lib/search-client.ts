import { liteClient } from "algoliasearch/lite";
import { createDocsSearch } from "./fumadocs-search";
import { publicSearchConfig } from "./search";

const config = publicSearchConfig();
export const fumadocsSearch = createDocsSearch(liteClient(config.appId, config.apiKey), config.indexName);
