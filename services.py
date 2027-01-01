import logging

from extract import get_embedding, get_embedding_batch, compare_cognitive_nodes
from database import match_similar_nodes, save_extraction_transaction, save_semantic_edge

logger = logging.getLogger(__name__)


class ExtractionProcessingError(RuntimeError):
    """The extraction could not reach or complete the database transaction."""


class TransactionStatusUnknownError(RuntimeError):
    """The transaction call failed, so database state could not be confirmed."""

def process_extraction(user_input, result, reaction_type=None, reaction_note=None):
    """
    save the extraction result into database, and do semantic matching after transaction
    Used in api.py, app.py
    """

    # Step 1: Calculate all new node embeddings, make up a payload for the transaction
    nodes_payload = []
    embeddings_by_temp_id = {}

    # test error handling: transaction should fail if any node has an invalid embedding
    # nodes_payload.append({
    #     "temp_id": "FAKE_BROKEN",
    #     "label": "測試用故意壞掉的節點",
    #     "status": "active",
    #     "embedding": "not_a_valid_vector"   # 故意塞一個不合法的向量格式
    # })
    
    # for node in result.get("nodes", []):
    #     # get embedding one by one
    #     embedding = get_embedding(node["label"])
    #     embeddings_by_temp_id[node["id"]] = embedding
    #     nodes_payload.append({
    #         "temp_id": node["id"],
    #         "label": node["label"],
    #         "status": node["status"],
    #         "embedding": embedding
    #     })

    nodes = result.get("nodes", [])
    labels = [node["label"] for node in nodes]
    try:
        embeddings = get_embedding_batch(labels) if labels else []
        if len(embeddings) != len(nodes):
            raise ExtractionProcessingError(
                f"Embedding count mismatch: expected {len(nodes)}, received {len(embeddings)}."
            )
    except ExtractionProcessingError:
        logger.exception("Embedding generation failed before the database transaction.")
        raise
    except Exception as e:
        logger.exception("Embedding generation failed before the database transaction.")
        raise ExtractionProcessingError("Embedding generation failed.") from e

    for node, embedding in zip(nodes, embeddings):
        embeddings_by_temp_id[node["id"]] = embedding
        nodes_payload.append({
            "temp_id": node["id"],
            "label": node["label"],
            "status": node["status"],
            "embedding": embedding
        })
        
    edges_payload = [
        {
            "from": e["from"],
            "to": e["to"],
            "weight": e["weight"], 
            "reason": e["reason"]
        } 
        for e in result.get("edges", [])
    ]

    gaps_payload = [
        {
            "node": g["node"],
            "unfinished": g["unfinished"]
        }
        for g in result.get("gaps", [])
    ]

    # Step 2: save the entry + nodes + edges + gaps as a single atomic transaction
    try:
        tx_result = save_extraction_transaction(
            user_input,
            result.get("forward_question"),
            nodes_payload,
            edges_payload,
            gaps_payload,
            reaction_type=reaction_type,
            reaction_note=reaction_note
        )
    except Exception as e:
        logger.exception("Database transaction call failed; transaction status is unknown.")
        raise TransactionStatusUnknownError(
            "Database transaction status could not be confirmed."
        ) from e

    node_id_map = {}
    try:
        if not isinstance(tx_result, dict):
            raise ValueError("Database transaction returned an invalid result.")

        returned_node_id_map = tx_result.get("node_id_map")
        expected_temp_ids = {node["id"] for node in nodes}
        if (
            not isinstance(returned_node_id_map, dict)
            or set(returned_node_id_map) != expected_temp_ids
            or any(
                type(db_id) is not int or db_id <= 0
                for db_id in returned_node_id_map.values()
            )
        ):
            raise ValueError("Database transaction returned an invalid node ID mapping.")

        node_id_map = returned_node_id_map
        new_node_ids = set(node_id_map.values())

        # Step 3: do semantic matching(two-step filtering) after transaction
        for node in nodes:
            my_db_id = node_id_map[node["id"]]
            embedding = embeddings_by_temp_id[node["id"]]
            candidates = match_similar_nodes(embedding, match_count=2)
            for candidate in candidates:
                if candidate["id"] in new_node_ids or candidate["similarity"] < 0.8:
                    continue
                comparison = compare_cognitive_nodes(node["label"], candidate["label"])
                if comparison.get("similar"):
                    save_semantic_edge(
                        source_id=my_db_id,
                        target_id=candidate["id"],
                        similarity=comparison.get("similarity", 0),
                        reason=comparison.get("reason", "Semantic similarity detected")
                    )
    except Exception:
        logger.exception(
            "Post-transaction matching failed after the database transaction succeeded."
        )
        return {
            "node_id_map": node_id_map,
            "matching_status": "incomplete",
        }

    return {
        "node_id_map": node_id_map,
        "matching_status": "complete",
    }