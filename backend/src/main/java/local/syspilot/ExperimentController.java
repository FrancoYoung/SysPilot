package local.syspilot;

import java.time.Duration;
import java.util.Map;

import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestClient;

@RestController
@RequestMapping("/api")
class ExperimentController {
    private final RestClient worker;

    ExperimentController(RestClient.Builder builder) {
        var requests = new SimpleClientHttpRequestFactory();
        requests.setConnectTimeout(Duration.ofSeconds(2));
        requests.setReadTimeout(Duration.ofSeconds(15));
        worker = builder.baseUrl("http://127.0.0.1:8000").requestFactory(requests).build();
    }

    @GetMapping("/health")
    ResponseEntity<?> health() {
        return forward(HttpMethod.GET, "/api/health", null);
    }

    @GetMapping("/processes")
    ResponseEntity<?> processes() {
        return forward(HttpMethod.GET, "/api/processes", null);
    }

    @GetMapping("/experiment")
    ResponseEntity<?> experiment() {
        return forward(HttpMethod.GET, "/api/experiment", null);
    }

    @PostMapping("/experiment/{action:auto|auto-result|start|baseline|pressure|release|preview|trial|trial-cancel|apply|revert|stop}")
    ResponseEntity<?> action(@PathVariable String action, @RequestBody(required = false) String body) {
        return forward(HttpMethod.POST, "/api/experiment/" + action, body == null ? "{}" : body);
    }

    private ResponseEntity<?> forward(HttpMethod method, String path, String body) {
        try {
            var request = worker.method(method).uri(path);
            if (body != null) {
                request.contentType(MediaType.APPLICATION_JSON).body(body);
            }
            return request.exchange((sent, response) -> {
                var result = ResponseEntity.status(response.getStatusCode());
                var type = response.getHeaders().getContentType();
                if (type != null) {
                    result.contentType(type);
                }
                return result.body(response.getBody().readAllBytes());
            });
        } catch (ResourceAccessException e) {
            return ResponseEntity.status(503).body(Map.of("detail", "实验服务暂不可用，请确认 Python 服务已经启动。"));
        }
    }
}
