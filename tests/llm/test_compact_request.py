"""Compact HTTP encoding retains tool schemas, arguments and redaction policy."""
import json,unittest
from unittest.mock import Mock
from agent.llm.interface import Message,ToolDefinition
from agent.llm.ollama import OllamaAdapter,OllamaConfig

class CompactRequestTests(unittest.TestCase):
    def test_compact_encoding_preserves_native_call_and_schema(self):
        tool=ToolDefinition('service_status','Read service state',dict(type='object',
            properties=dict(unit=dict(type='string',const='nginx.service')),required=['unit'],additionalProperties=False))
        response=dict(model=OllamaConfig().model,done=True,done_reason='stop',
            message=dict(role='assistant',content='',tool_calls=[dict(function=dict(name=tool.name,arguments=dict(unit='nginx.service')))]))
        http=Mock();http.post.return_value=json.dumps(response).encode()
        result=OllamaAdapter(transport=http).complete((Message('user','Synthetic service read'),),(tool,),require_tool=True)
        body=http.post.call_args.args[1];payload=json.loads(body)
        self.assertLess(len(body),len(json.dumps(payload,ensure_ascii=False).encode()))
        self.assertEqual(payload['tools'][0]['function']['parameters'],tool.parameters)
        self.assertEqual(result.tool_calls[0].arguments,{'unit':'nginx.service'})
        self.assertEqual(payload['options']['num_ctx'],4096)
        self.assertEqual(payload['options']['num_predict'],256)
        http.post.assert_called_once()

if __name__=='__main__':unittest.main()
