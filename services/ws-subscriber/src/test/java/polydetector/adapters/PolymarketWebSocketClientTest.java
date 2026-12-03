package polydetector.adapters;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.google.gson.JsonElement;
import com.google.gson.JsonParser;
import java.util.List;
import java.util.stream.IntStream;
import org.junit.jupiter.api.Test;

class PolymarketWebSocketClientTest {

    @Test
    void updateSubscribesAddedAndUnsubscribesRemoved() {
        List<String> messages = PolymarketWebSocketClient.updateMessages(List.of("a", "b"), List.of("b", "c"));
        assertEquals(List.of(
                "{\"assets_ids\":[\"c\"],\"operation\":\"subscribe\"}",
                "{\"assets_ids\":[\"a\"],\"operation\":\"unsubscribe\"}"), messages);
    }

    @Test
    void largeSubscriptionsAreSplitSoEveryAssetGetsItsSnapshot() {
        List<String> ids = IntStream.range(0, 1201).mapToObj(i -> "id" + i).toList();

        List<String> fresh = PolymarketWebSocketClient.subscriptionMessages(ids);
        List<String> update = PolymarketWebSocketClient.updateMessages(List.of(), ids);

        assertEquals(List.of(500, 500, 201), fresh.stream().map(m -> idsIn(m).size()).toList());
        assertEquals(ids, fresh.stream().flatMap(m -> idsIn(m).stream()).toList());
        assertTrue(fresh.get(0).endsWith("\"type\":\"market\"}"));
        assertTrue(fresh.get(1).endsWith("\"operation\":\"subscribe\"}"));
        assertEquals(List.of(500, 500, 201), update.stream().map(m -> idsIn(m).size()).toList());
        assertEquals(1, PolymarketWebSocketClient.subscriptionMessages(ids.subList(0, 500)).size());
    }

    private static List<String> idsIn(String message) {
        return JsonParser.parseString(message).getAsJsonObject().getAsJsonArray("assets_ids")
                .asList().stream().map(JsonElement::getAsString).toList();
    }

    @Test
    void reorderedSameSetSendsNothing() {
        assertTrue(PolymarketWebSocketClient.updateMessages(List.of("a", "b"), List.of("b", "a")).isEmpty());
    }
}
